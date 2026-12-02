"""Mercados de Morpho (CreateMarket) y metadatos de los tokens que aparecen en las liquidaciones.

Uso (desde la raíz de vigia-core, después de descargar_liquidaciones.py):
    uv run --env-file .env python scripts/metadatos.py

Genera data/mercados_morpho.parquet (todos los mercados de Base) y data/tokens.parquet.
"""

import asyncio
import os
import sys
from pathlib import Path

import hypersync
import polars as pl

from vigia import rpc, tokens
from vigia.indexer import eventos as E
from vigia.indexer import mercados as M

HASTA = 62_760_776
DATOS = Path("data")


async def main() -> None:
    token_envio = os.environ.get("ENVIO_API_TOKEN", "").strip()
    clave_alchemy = os.environ.get("ALCHEMY_API_KEY", "").strip()
    if not token_envio or not clave_alchemy:
        sys.exit("Faltan ENVIO_API_TOKEN o ALCHEMY_API_KEY en .env")

    liq_morpho = pl.read_parquet(DATOS / "liq_morpho.parquet")
    liq_aave = pl.read_parquet(DATOS / "liq_aave.parquet")

    # 1. Todos los mercados de Morpho Blue en Base, desde su despliegue
    cliente = hypersync.HypersyncClient(
        hypersync.ClientConfig(url="https://base.hypersync.xyz", api_token=token_envio)
    )
    logs = await E.descargar(cliente, M.CREATE_MARKET, 0, HASTA)
    mercados = M.a_tabla(logs)
    mercados.write_parquet(DATOS / "mercados_morpho.parquet")
    print(f"Mercados de Morpho en Base: {mercados.height:,}")

    usados = liq_morpho["market_id"].unique()
    faltan = set(usados.to_list()) - set(mercados["market_id"].to_list())
    print(f"Mercados con liquidaciones: {usados.len()} (sin CreateMarket: {len(faltan)})")
    con_liq = mercados.filter(pl.col("market_id").is_in(usados.implode()))

    # 2. Tokens: los de los mercados liquidados de Morpho y los activos de Aave
    tokens_morpho = set(con_liq["token_prestado"]) | set(con_liq["token_colateral"])
    tokens_aave = set(liq_aave["activo_colateral"]) | set(liq_aave["activo_deuda"])
    llamar = rpc.cliente_rpc(f"https://base-mainnet.g.alchemy.com/v2/{clave_alchemy}")
    tabla_tokens = tokens.leer_tokens(llamar, tokens_morpho | tokens_aave)
    tabla_tokens.write_parquet(DATOS / "tokens.parquet")
    sin_decimales = tabla_tokens.filter(pl.col("decimales").is_null())
    print(
        f"Tokens: {len(tokens_morpho)} en Morpho, {len(tokens_aave)} en Aave, "
        f"{tabla_tokens.height} distintos; sin decimales: {sin_decimales.height}"
    )

    # 3. Resúmenes para comparar con el plan
    sim = dict(zip(tabla_tokens["direccion"], tabla_tokens["simbolo"], strict=True))
    por_mercado = (
        liq_morpho.group_by("market_id")
        .len("eventos")
        .join(con_liq, on="market_id")
        .with_columns(
            pl.concat_str(
                pl.col("token_colateral").replace_strict(sim, default="?"),
                pl.lit("→"),
                pl.col("token_prestado").replace_strict(sim, default="?"),
            ).alias("par")
        )
        .sort("eventos", descending=True)
    )
    print("\nEventos por LLTV:")
    for fila in por_mercado.group_by("lltv_f").agg(pl.sum("eventos")).sort("lltv_f").iter_rows():
        print(f"  {fila[0]:.3f}: {fila[1]:>6,}")
    print("\nMercados con más eventos:")
    for par, lltv, n, lif in (
        por_mercado.select("par", "lltv_f", "eventos", "lif_f").head(10).iter_rows()
    ):
        print(f"  {par:<18} LLTV {lltv:.3f}  LIF {lif:.4f}  {n:>6,} eventos")
    print("\nTokens de Aave:")
    for d, s, dec in tabla_tokens.filter(pl.col("direccion").is_in(list(tokens_aave))).iter_rows():
        print(f"  {s or '?':<10} {dec}  {d}")


if __name__ == "__main__":
    asyncio.run(main())
