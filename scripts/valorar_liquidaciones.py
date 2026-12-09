"""Pasa a USD las liquidaciones descargadas, con precios diarios de DefiLlama.

Uso (desde la raíz de vigia-core, después de descargar_liquidaciones.py y metadatos.py):
    uv run python scripts/valorar_liquidaciones.py

Genera data/precios_diarios.parquet y data/liq_{morpho,aave}_usd.parquet.
"""

from datetime import date
from pathlib import Path

import polars as pl

from vigia import precios, valoracion

DATOS = Path("data")
DESDE, DIAS = date(2026, 9, 26), 63  # 26-sep a 27-nov-2026


def millones(columna: pl.Series) -> str:
    return f"{float(columna.sum()) / 1e6:,.2f} M$"


def mayor(columna: pl.Series) -> str:
    valores = columna.drop_nulls().to_list()
    return f"{max(valores, default=0.0):,.0f} $"


def main() -> None:
    liq_m = pl.read_parquet(DATOS / "liq_morpho.parquet")
    liq_a = pl.read_parquet(DATOS / "liq_aave.parquet")
    mercados = pl.read_parquet(DATOS / "mercados_morpho.parquet")
    tokens = pl.read_parquet(DATOS / "tokens.parquet")

    tabla_precios = precios.precios_diarios(tokens["direccion"], DESDE, DIAS)
    tabla_precios.write_parquet(DATOS / "precios_diarios.parquet")
    con_precio = set(tabla_precios["direccion"])

    m = valoracion.valorar_morpho(liq_m, mercados, tokens, tabla_precios)
    a = valoracion.valorar_aave(liq_a, tokens, tabla_precios)
    m.write_parquet(DATOS / "liq_morpho_usd.parquet")
    a.write_parquet(DATOS / "liq_aave_usd.parquet")

    usados_m = (
        mercados.filter(pl.col("market_id").is_in(liq_m["market_id"].unique().implode()))
        .select(pl.concat_list("token_prestado", "token_colateral").explode())
        .to_series()
        .unique()
    )
    print(f"Tokens con precio: {len(con_precio)} de {tokens.height}")
    print(f"  de los de Morpho: {usados_m.is_in(list(con_precio)).sum()} de {usados_m.len()}")

    print("\nMORPHO")
    print(
        f"  eventos con deuda valorada:     {m['repaid_usd'].is_not_null().sum():,} de {m.height:,}"
    )
    print(
        f"  eventos con todo valorado:      {m.drop_nulls(['repaid_usd', 'seized_usd']).height:,}"
    )
    print(f"  deuda repagada:                 {millones(m['repaid_usd'])}")
    print(f"  colateral incautado:            {millones(m['seized_usd'])}")
    print(
        f"  deuda incobrable:               {millones(m['bad_debt_usd'])} en "
        f"{m.filter(pl.col('bad_debt_assets') != '0').height} eventos con importe, "
        f"{m.filter(pl.col('bad_debt_usd') > 0).height} valorados en más de 0 $"
    )
    print(f"  eventos materiales (>= 100 $):  {m.filter(pl.col('repaid_usd') >= 100).height:,}")
    print(f"  mayor evento:                   {mayor(m['repaid_usd'])}")

    print("\nAAVE")
    print(
        f"  eventos con deuda valorada:     {a['debt_usd'].is_not_null().sum():,} de {a.height:,}"
    )
    print(f"  deuda repagada:                 {millones(a['debt_usd'])}")
    print(f"  colateral incautado:            {millones(a['collateral_usd'])}")
    print(f"  eventos materiales (>= 100 $):  {a.filter(pl.col('debt_usd') >= 100).height:,}")
    print(f"  mayor evento:                   {mayor(a['debt_usd'])}")


if __name__ == "__main__":
    main()
