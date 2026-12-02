"""Pasar los importes de las liquidaciones a dólares.

USD = cantidad en unidades mínimas ÷ 10^decimales del token x precio del token ese día (UTC).

El «precio del día» es el punto de DefiLlama de las 00:00 UTC de ese mismo día. Se comprobó en
T02 que reproduce el plan mejor que el de las 00:00 del día siguiente (el «cierre»): con el cierre,
la deuda de Aave se desvía un 2,6 % en lugar de un 0,7 %.

Es analítica, no decide si una posición es liquidable, así que se usa coma flotante (ADR-001).
Si a un evento le falta el precio o los decimales de algún token, su valor queda vacío (null):
nunca se rellena con un valor inventado.
"""

import polars as pl


def _dia(ts: str = "ts") -> pl.Expr:
    """Día UTC de una marca de tiempo Unix en segundos."""
    return pl.from_epoch(pl.col(ts), time_unit="s").dt.date().alias("dia")


def _usd(cantidad: str, token: str) -> pl.Expr:
    """Expresión: columna de cantidad (texto) → USD, usando las columnas dec_<token> y p_<token>."""
    return (
        pl.col(cantidad).cast(pl.Float64)
        / pl.lit(10.0).pow(pl.col(f"dec_{token}"))
        * pl.col(f"p_{token}")
    )


def _anadir_token(
    tabla: pl.DataFrame, col: str, tokens: pl.DataFrame, precios: pl.DataFrame
) -> pl.DataFrame:
    """Añade dec_<col> y p_<col> (decimales y precio del día) del token de la columna ``col``."""
    decs = tokens.select(pl.col("direccion").alias(col), pl.col("decimales").alias(f"dec_{col}"))
    ps = precios.select(pl.col("direccion").alias(col), "dia", pl.col("precio").alias(f"p_{col}"))
    return tabla.join(decs, on=col, how="left").join(ps, on=[col, "dia"], how="left")


def valorar_morpho(
    liq: pl.DataFrame, mercados: pl.DataFrame, tokens: pl.DataFrame, precios: pl.DataFrame
) -> pl.DataFrame:
    """Añade los tokens del mercado y repaid_usd, seized_usd y bad_debt_usd."""
    t = liq.with_columns(_dia()).join(
        mercados.select("market_id", "token_prestado", "token_colateral", "lltv_f", "lif_f"),
        on="market_id",
        how="left",
    )
    t = _anadir_token(t, "token_prestado", tokens, precios)
    t = _anadir_token(t, "token_colateral", tokens, precios)
    return t.with_columns(
        _usd("repaid_assets", "token_prestado").alias("repaid_usd"),
        _usd("seized_assets", "token_colateral").alias("seized_usd"),
        _usd("bad_debt_assets", "token_prestado").alias("bad_debt_usd"),
    )


def valorar_aave(liq: pl.DataFrame, tokens: pl.DataFrame, precios: pl.DataFrame) -> pl.DataFrame:
    """Añade debt_usd (deuda cubierta) y collateral_usd (colateral liquidado)."""
    t = liq.with_columns(_dia())
    t = _anadir_token(t, "activo_deuda", tokens, precios)
    t = _anadir_token(t, "activo_colateral", tokens, precios)
    return t.with_columns(
        _usd("debt_to_cover", "activo_deuda").alias("debt_usd"),
        _usd("liquidated_collateral", "activo_colateral").alias("collateral_usd"),
    )
