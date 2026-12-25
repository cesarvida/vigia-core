"""Los 10 colaterales con más deuda en cada trimestre, de Morpho Blue y Aave V3.

Uso (desde la raíz de vigia-core, tarda unos 10 minutos):
    uv run --env-file .env python scripts/colaterales.py

Solo lee la base de datos. Mira dos cortes al mes desde enero de 2025 y genera:
- data/colaterales_cortes.parquet: la deuda de cada colateral en cada corte;
- data/colaterales_descartes.parquet: los mercados de Morpho que no cuentan, y por qué;
- data/colaterales.parquet: los 10 primeros de cada trimestre.

Al final enseña los descartes, para repasarlos a ojo: primero, los de tokens que DefiLlama conoce,
que son los que podrían ser un error.
"""

import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from vigia import bd, config, fuentes, precios, progreso, tokens
from vigia import colaterales as C
from vigia.precios import Precio
from vigia.tokens import Token

DATOS = Path("data")
DESDE = date(2025, 1, 1)
A_LA_VISTA = 20

Filas = list[tuple[object, ...]]


def morpho(url: str, cortes: list[C.Corte]) -> tuple[Filas, Filas]:
    """Filas de ``C.ESQUEMA`` y de ``C.ESQUEMA_DESCARTES``."""
    llamar = fuentes.nodo()
    cliente = precios.ClienteDefiLlama()
    filas: Filas = []
    descartes: Filas = []
    with bd.conectar(url) as con:
        por_corte = list(C.leer_morpho(con, cortes))
    for corte, mercados in por_corte:
        momento = int(corte.momento.timestamp())

        def precio_de(d: Iterable[str], ts: int = momento) -> dict[str, Precio]:
            return precios.precios_en(
                d, ts, cliente=cliente, antiguedad=C.ANTIGUEDAD_PRECIO, momentos=C.MOMENTOS_PRECIO
            )

        def token_de(d: Iterable[str], bloque: int = corte.bloque) -> dict[str, Token]:
            return {t.direccion: t for t in tokens.leer_tokens(llamar, d, bloque)}

        total, fuera = C.filtrar_morpho(mercados, precio_de, token_de)
        filas += [(corte.momento, "morpho", c, usd) for c, usd in total.items()]
        descartes += [
            (corte.momento, d.mercado.id, d.mercado.colateral, d.mercado.prestado, d.motivo, d.usd)
            for d in fuera
        ]
    print("Morpho, listo", flush=True)
    return filas, descartes


def aave(url: str, cortes: list[C.Corte]) -> Filas:
    llamar = fuentes.nodo()
    filas: Filas = []
    with bd.conectar(url) as con:
        decimales: dict[str, int] = dict(
            con.execute(
                "SELECT DISTINCT asset, decimals FROM aave.reserves WHERE chain_id = %s",
                (config.BASE,),
            ).fetchall()
        )
        for corte, posiciones in C.leer_aave(con, cortes):
            activos = sorted(posiciones["activo"].unique())
            valores = C.valores_aave(llamar, activos, decimales, corte.bloque)
            filas += [
                (corte.momento, "aave", c, usd)
                for c, usd in C.repartir(posiciones, valores).items()
            ]
    print("Aave, listo", flush=True)
    return filas


def ver_descartes(descartes: pl.DataFrame, cuentan: set[str], nombres: dict[str, str]) -> None:
    """``cuentan``: los colaterales que no se han descartado en algún otro mercado o corte."""
    sin_prestado = descartes.filter(pl.col("motivo") == C.PRESTADO_SIN_PRECIO)
    otros = descartes.filter(pl.col("motivo") != C.PRESTADO_SIN_PRECIO)
    con_precio = set(otros["prestado"]) | set(precios.precios_actuales(sin_prestado["prestado"]))
    a_veces = sin_prestado.filter(pl.col("prestado").is_in(list(con_precio)))
    print("\nTokens prestados que DefiLlama conoce, pero sin precio fiable en algún corte:")
    for t, n in (
        a_veces.group_by("prestado").agg(pl.col("corte").n_unique()).sort("prestado").rows()
    ):
        print(f"  {nombres.get(t, t):<24} en {n} cortes")

    resumen = C.resumir_descartes(otros)
    conocidos = cuentan | set(precios.precios_actuales(resumen["colateral"]))
    es_conocido = pl.col("colateral").is_in(list(conocidos))
    for titulo, grupo in (
        ("que DefiLlama conoce", resumen.filter(es_conocido)),
        ("que DefiLlama no conoce", resumen.filter(~es_conocido)),
    ):
        print(f"\nColaterales descartados {titulo}: {grupo.height}. Los de más deuda:")
        for f in grupo.head(A_LA_VISTA).iter_rows(named=True):
            print(
                f"  {nombres.get(f['colateral'], f['colateral']):<24}{f['maximo'] / 1e6:>12,.2f} M$"
                f"  {f['mercados']:>3} mercados, {f['cortes']:>2} cortes: {f['motivos']}"
            )


def main() -> None:
    DATOS.mkdir(exist_ok=True)
    url = config.variable("DATABASE_URL")
    with bd.conectar(url) as con:
        cortes = C.leer_cortes(con, C.momentos(DESDE, datetime.now(UTC)))
        completo = min(progreso.leer(con, progreso.eventos(p)) for p in ("morpho", "aave"))
        nombres: dict[str, str] = dict(
            con.execute(
                "SELECT address, symbol FROM tokens WHERE chain_id = %s AND symbol IS NOT NULL",
                (config.BASE,),
            ).fetchall()
        )
    if completo < cortes[-1].bloque:
        sys.exit(f"Faltan eventos: solo están completos hasta el bloque {completo:,}")
    print(
        f"{len(cortes)} cortes, de {cortes[0].momento:%d-%m-%Y} a {cortes[-1].momento:%d-%m-%Y}",
        flush=True,
    )
    with ThreadPoolExecutor(2) as hilos:
        de_morpho, de_aave = hilos.submit(morpho, url, cortes), hilos.submit(aave, url, cortes)
        filas_morpho, filas_descartes = de_morpho.result()
        filas = filas_morpho + de_aave.result()

    todas = pl.DataFrame(filas, schema=C.ESQUEMA, orient="row")
    con_garantia = todas.filter(pl.col("colateral") != "")
    deudas, descartes = C.rescatar(
        con_garantia, pl.DataFrame(filas_descartes, schema=C.ESQUEMA_DESCARTES, orient="row")
    )
    primeros = C.clasificar(deudas)
    deudas.sort("corte", "protocolo", "usd").write_parquet(DATOS / "colaterales_cortes.parquet")
    descartes.write_parquet(DATOS / "colaterales_descartes.parquet")
    primeros.write_parquet(DATOS / "colaterales.parquet")

    faltan = set(primeros["colateral"]) - set(nombres)
    nombres |= {t.direccion: t.simbolo or "?" for t in tokens.leer_tokens(fuentes.nodo(), faltan)}
    for (trimestre,), grupo in primeros.group_by("trimestre", maintain_order=True):
        cubierto = float(grupo["parte"].sum())
        print(f"\n{trimestre} ({grupo['cortes'][0]} cortes): {cubierto:.1%} de la deuda")
        for f in grupo.iter_rows(named=True):
            print(
                f"  {f['puesto']:>2}. {nombres[f['colateral']]:<24}{f['usd'] / 1e6:>9,.1f} M$"
                f"  (Aave {f['aave'] / 1e6:>7,.1f})  máximo {f['maximo'] / 1e6:>8,.1f}"
            )
    distintos = primeros["colateral"].unique()
    print(f"\nEn total, {distintos.len()} colaterales distintos")
    sin_garantia = todas.filter(pl.col("colateral") == "")["usd"].to_list()
    print(f"Aave, deuda sin garantía detrás: como mucho {max(sin_garantia):,.0f} $ en un corte")
    antes, ahora = (d.group_by("corte").agg(pl.sum("usd")) for d in (con_garantia, deudas))
    rescatado = antes.join(ahora, on="corte").select(pl.col("usd_right") - pl.col("usd"))
    print(
        "Deuda que cuenta aunque ese día faltara el precio de la garantía: como mucho"
        f" {max(rescatado.to_series().to_list()) / 1e6:,.1f} M$ en un corte"
    )
    ver_descartes(descartes, set(deudas["colateral"]), nombres)


if __name__ == "__main__":
    main()
