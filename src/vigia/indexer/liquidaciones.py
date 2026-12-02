"""Descarga y decodificación de eventos de liquidación de Morpho Blue y Aave V3 en Base.

Un log de Ethereum tiene:
- ``topics``: hasta 4 palabras de 32 bytes. La primera (topic0) identifica el evento (hash de su
  firma); las siguientes son los parámetros marcados como ``indexed``.
- ``data``: el resto de parámetros, uno por palabra de 32 bytes.

Los importes (``uint256``) pueden tener hasta 78 dígitos, así que se guardan como texto decimal
para no perder precisión (ADR-001: enteros, nunca coma flotante).
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

import hypersync
import polars as pl


@dataclass(frozen=True)
class Evento:
    protocolo: str
    direccion: str
    firma: str

    @property
    def topic0(self) -> str:
        return str(hypersync.signature_to_topic0(self.firma))


MORPHO_LIQUIDATE = Evento(
    protocolo="morpho",
    direccion="0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb",
    firma=(
        "Liquidate(bytes32 indexed id, address indexed caller, address indexed borrower, "
        "uint256 repaidAssets, uint256 repaidShares, uint256 seizedAssets, "
        "uint256 badDebtAssets, uint256 badDebtShares)"
    ),
)
AAVE_LIQUIDATION_CALL = Evento(
    protocolo="aave",
    direccion="0xA238Dd80C259a72e81d7e4664a9801593F98d1c5",
    firma=(
        "LiquidationCall(address indexed collateralAsset, address indexed debtAsset, "
        "address indexed user, uint256 debtToCover, uint256 liquidatedCollateralAmount, "
        "address liquidator, bool receiveAToken)"
    ),
)


@dataclass(frozen=True)
class LogCrudo:
    """Un log tal como llega de la cadena, más la marca de tiempo de su bloque."""

    bloque: int
    ts: int
    tx_hash: str
    log_index: int
    topics: tuple[str, ...]
    data: str


# --------------------------------------------------------------------------- decodificación


def palabras(data: str) -> list[str]:
    """Divide el campo ``data`` (hex con 0x) en palabras de 32 bytes (64 caracteres hex)."""
    cuerpo = data.removeprefix("0x")
    if len(cuerpo) % 64:
        raise ValueError(f"data no es múltiplo de 32 bytes ({len(cuerpo) // 2} bytes)")
    return [cuerpo[i : i + 64] for i in range(0, len(cuerpo), 64)]


def a_entero(palabra: str) -> str:
    """uint256 en hex → entero en texto decimal (sin pérdida)."""
    return str(int(palabra, 16))


def a_direccion(palabra: str) -> str:
    """Palabra de 32 bytes → dirección de 20 bytes en minúsculas (los 40 últimos caracteres)."""
    return "0x" + palabra.removeprefix("0x")[-40:].lower()


def decodificar_morpho(log: LogCrudo) -> dict[str, Any]:
    """``Liquidate``: topics = [firma, id, caller, borrower]; data = 5 palabras uint256."""
    if len(log.topics) != 4:
        raise ValueError(f"Liquidate con {len(log.topics)} topics en {log.tx_hash}")
    p = palabras(log.data)
    if len(p) != 5:
        raise ValueError(f"Liquidate con {len(p)} palabras de data en {log.tx_hash}")
    return {
        "bloque": log.bloque,
        "ts": log.ts,
        "tx_hash": log.tx_hash,
        "log_index": log.log_index,
        "market_id": log.topics[1].lower(),
        "liquidador": a_direccion(log.topics[2]),
        "prestatario": a_direccion(log.topics[3]),
        "repaid_assets": a_entero(p[0]),
        "repaid_shares": a_entero(p[1]),
        "seized_assets": a_entero(p[2]),
        "bad_debt_assets": a_entero(p[3]),
        "bad_debt_shares": a_entero(p[4]),
    }


def decodificar_aave(log: LogCrudo) -> dict[str, Any]:
    """``LiquidationCall``: topics = [firma, colateral, deuda, usuario];
    data = debtToCover, liquidatedCollateralAmount, liquidator, receiveAToken."""
    if len(log.topics) != 4:
        raise ValueError(f"LiquidationCall con {len(log.topics)} topics en {log.tx_hash}")
    p = palabras(log.data)
    if len(p) != 4:
        raise ValueError(f"LiquidationCall con {len(p)} palabras de data en {log.tx_hash}")
    return {
        "bloque": log.bloque,
        "ts": log.ts,
        "tx_hash": log.tx_hash,
        "log_index": log.log_index,
        "activo_colateral": a_direccion(log.topics[1]),
        "activo_deuda": a_direccion(log.topics[2]),
        "prestatario": a_direccion(log.topics[3]),
        "debt_to_cover": a_entero(p[0]),
        "liquidated_collateral": a_entero(p[1]),
        "liquidador": a_direccion(p[2]),
        "receive_atoken": int(p[3], 16) != 0,
    }


DECODIFICADORES: dict[str, Callable[[LogCrudo], dict[str, Any]]] = {
    "morpho": decodificar_morpho,
    "aave": decodificar_aave,
}


def a_tabla(evento: Evento, logs: Iterable[LogCrudo]) -> pl.DataFrame:
    """Decodifica los logs, quita duplicados por (tx_hash, log_index) y ordena por bloque."""
    filas = [DECODIFICADORES[evento.protocolo](lg) for lg in logs]
    if not filas:
        return pl.DataFrame()
    return (
        pl.DataFrame(filas, infer_schema_length=None)
        .unique(subset=["tx_hash", "log_index"], keep="first")
        .sort(["bloque", "log_index"])
    )


# --------------------------------------------------------------------------- descarga


class ClienteHyperSync(Protocol):
    async def get(self, query: hypersync.Query) -> Any: ...


async def descargar(
    cliente: ClienteHyperSync,
    evento: Evento,
    desde: int,
    hasta: int,
    al_avanzar: Callable[[int], None] | None = None,
) -> list[LogCrudo]:
    """Todos los logs de ``evento`` entre los bloques ``desde`` y ``hasta`` (ambos incluidos).

    HyperSync responde por trozos: cada respuesta trae ``next_block`` para seguir.
    Su ``to_block`` es exclusivo, por eso se pide hasta ``hasta + 1``.
    """
    seleccion = hypersync.FieldSelection(
        log=[
            hypersync.LogField.BLOCK_NUMBER,
            hypersync.LogField.LOG_INDEX,
            hypersync.LogField.TRANSACTION_HASH,
            hypersync.LogField.TOPIC0,
            hypersync.LogField.TOPIC1,
            hypersync.LogField.TOPIC2,
            hypersync.LogField.TOPIC3,
            hypersync.LogField.DATA,
        ],
        block=[hypersync.BlockField.NUMBER, hypersync.BlockField.TIMESTAMP],
    )
    filtro = [hypersync.LogSelection(address=[evento.direccion], topics=[[evento.topic0]])]
    fin = hasta + 1
    logs: list[LogCrudo] = []
    bloque = desde
    while bloque < fin:
        consulta = hypersync.Query(
            from_block=bloque, to_block=fin, logs=filtro, field_selection=seleccion
        )
        resp = await cliente.get(consulta)
        horas = {b.number: int(b.timestamp, 16) for b in resp.data.blocks}
        for lg in resp.data.logs:
            if lg.block_number not in horas:
                raise RuntimeError(f"HyperSync no devolvió la hora del bloque {lg.block_number}")
            logs.append(
                LogCrudo(
                    bloque=lg.block_number,
                    ts=horas[lg.block_number],
                    tx_hash=lg.transaction_hash,
                    log_index=lg.log_index,
                    topics=tuple(t for t in lg.topics if t is not None),
                    data=lg.data,
                )
            )
        if resp.next_block <= bloque:
            raise RuntimeError(f"HyperSync no avanzó desde el bloque {bloque}")
        bloque = resp.next_block
        if al_avanzar:
            al_avanzar(bloque)
    return logs
