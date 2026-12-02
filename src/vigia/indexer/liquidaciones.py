"""Liquidaciones de Morpho Blue y Aave V3 en Base: qué eventos son y cómo se decodifican.

La descarga y las piezas comunes (Evento, LogCrudo, palabras…) están en ``vigia.indexer.eventos``.
"""

from collections.abc import Callable, Iterable
from typing import Any

import polars as pl

from vigia.indexer.eventos import Evento, LogCrudo, a_direccion, a_entero, palabras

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
