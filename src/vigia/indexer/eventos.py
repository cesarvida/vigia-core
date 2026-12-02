"""Piezas comunes para descargar y decodificar eventos (logs) de contratos con HyperSync.

Un log de Ethereum tiene:
- ``topics``: hasta 4 palabras de 32 bytes. La primera (topic0) identifica el evento (hash de su
  firma); las siguientes son los parámetros marcados como ``indexed`` (como mucho 3).
- ``data``: el resto de parámetros, uno por palabra de 32 bytes.

Los importes (``uint256``) pueden tener hasta 78 dígitos, así que se guardan como texto decimal
para no perder precisión (ADR-001: enteros, nunca coma flotante).
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import hypersync


@dataclass(frozen=True)
class Evento:
    """Un tipo de evento de un contrato: quién lo emite y con qué firma."""

    protocolo: str
    direccion: str
    firma: str

    @property
    def topic0(self) -> str:
        return str(hypersync.signature_to_topic0(self.firma))


@dataclass(frozen=True)
class LogCrudo:
    """Un log tal como llega de la cadena, más la marca de tiempo de su bloque."""

    bloque: int
    ts: int
    tx_hash: str
    log_index: int
    topics: tuple[str, ...]
    data: str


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
