"""Mercados de Morpho Blue: parámetros fijados al crearse (evento ``CreateMarket``).

Cada mercado de Morpho Blue es un par aislado (colateral → token prestado) con su oráculo, su
modelo de tipo de interés (IRM) y su LLTV. Estos parámetros no cambian nunca: se leen una vez
del evento ``CreateMarket`` y valen para siempre.

``CreateMarket(Id indexed id, MarketParams marketParams)``
- topics = [firma, id]
- data = el struct MarketParams en línea: loanToken, collateralToken, oracle, irm, lltv
"""

from collections.abc import Iterable
from typing import Any

import polars as pl

from vigia.indexer.eventos import Evento, LogCrudo, a_direccion, a_entero, palabras

WAD = 10**18
"""Escala de Morpho para números con decimales: 1,0 se guarda como 10^18."""

CURSOR_LIQUIDACION = 3 * 10**17  # 0,3
LIF_MAXIMO = 115 * 10**16  # 1,15

CREATE_MARKET = Evento(
    protocolo="morpho",
    direccion="0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb",
    firma=(
        "CreateMarket(bytes32 indexed id, (address,address,address,address,uint256) marketParams)"
    ),
)


def lif_wad(lltv: int) -> int:
    """Factor de incentivo de liquidación (LIF) en WAD, con el redondeo del contrato.

    Morpho: ``min(1,15, 1 / (1 - 0,3 · (1 - LLTV)))``, que equivale a ``1 / (0,3·LLTV + 0,7)``.
    En el contrato: ``min(MAX_LIF, WAD.wDivDown(WAD - CURSOR.wMulDown(WAD - lltv)))``.
    """
    if not 0 <= lltv <= WAD:
        raise ValueError(f"LLTV fuera de rango: {lltv}")
    termino = CURSOR_LIQUIDACION * (WAD - lltv) // WAD  # wMulDown
    return min(LIF_MAXIMO, WAD * WAD // (WAD - termino))  # wDivDown


def decodificar_create_market(log: LogCrudo) -> dict[str, Any]:
    if len(log.topics) != 2:
        raise ValueError(f"CreateMarket con {len(log.topics)} topics en {log.tx_hash}")
    p = palabras(log.data)
    if len(p) != 5:
        raise ValueError(f"CreateMarket con {len(p)} palabras de data en {log.tx_hash}")
    lltv = int(p[4], 16)
    return {
        "market_id": log.topics[1].lower(),
        "token_prestado": a_direccion(p[0]),
        "token_colateral": a_direccion(p[1]),
        "oraculo": a_direccion(p[2]),
        "irm": a_direccion(p[3]),
        "lltv": a_entero(p[4]),
        "lif": str(lif_wad(lltv)),
        "lltv_f": lltv / WAD,  # solo para análisis y tablas legibles
        "lif_f": lif_wad(lltv) / WAD,
        "bloque_creacion": log.bloque,
        "ts_creacion": log.ts,
    }


def a_tabla(logs: Iterable[LogCrudo]) -> pl.DataFrame:
    """Un mercado por fila. Un id solo puede crearse una vez: si se repite, es un error."""
    filas = [decodificar_create_market(lg) for lg in logs]
    tabla = pl.DataFrame(filas, infer_schema_length=None).sort("bloque_creacion")
    if tabla["market_id"].n_unique() != tabla.height:
        raise ValueError("Hay mercados de Morpho creados dos veces: datos corruptos")
    return tabla
