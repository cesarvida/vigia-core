"""La tabla ``prices``: guardar, leer y resumir series de precios.

Una serie es una sucesión de precios de una misma cosa y de una misma fuente. ``ts`` es siempre la
hora a la que el precio **ya se conocía**, para no mirar nunca al futuro. El nombre dice en qué está
el precio, después del último guion: BTC-USDT, en USDT; wstETH-ETH, en ETH.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise

import polars as pl

from vigia.bd import Conexion

SIN_RED = 0
"""``chain_id`` de lo que no está en ninguna cadena, como el precio de una bolsa."""
HUECO = timedelta(hours=1)

ESQUEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "ts": pl.Datetime("us", "UTC"),
    "precio": pl.Float64,
}


@dataclass(frozen=True)
class Serie:
    nombre: str
    fuente: str
    """La bolsa, o la dirección del contrato."""
    red: int = SIN_RED

    @property
    def clave(self) -> tuple[int, str, str]:
        return self.red, self.nombre, self.fuente


_ES = "chain_id = %s AND asset = %s AND source = %s"


def guardar(con: Conexion, serie: Serie, precios: Mapping[int, float]) -> int:
    """Guarda ``precios`` (hora Unix → precio). Devuelve cuántos son nuevos o cambian."""
    if not precios:
        return 0
    cur = con.execute(
        """
        INSERT INTO prices (chain_id, asset, source, ts, price)
        SELECT %s, %s, %s, to_timestamp(v.ts), v.price
        FROM unnest(%s::bigint[], %s::double precision[]) AS v (ts, price)
        ON CONFLICT (chain_id, asset, source, ts) DO UPDATE SET price = EXCLUDED.price
        WHERE prices.price IS DISTINCT FROM EXCLUDED.price
        """,
        (*serie.clave, list(precios), list(precios.values())),
    )
    return cur.rowcount


def borrar(con: Conexion, serie: Serie, momentos: Collection[int]) -> int:
    """Borra los precios de esas horas Unix, si los hay. Devuelve cuántos había."""
    if not momentos:
        return 0
    return con.execute(
        f"DELETE FROM prices WHERE {_ES}"
        " AND ts IN (SELECT to_timestamp(t) FROM unnest(%s::bigint[]) AS t)",
        (*serie.clave, list(momentos)),
    ).rowcount


def ultimo(con: Conexion, serie: Serie) -> datetime | None:
    fila = con.execute(f"SELECT max(ts) FROM prices WHERE {_ES}", serie.clave).fetchone()
    assert fila is not None
    momento: datetime | None = fila[0]
    return momento


def leer(con: Conexion, serie: Serie, desde: datetime, hasta: datetime) -> pl.DataFrame:
    """Los precios de (desde, hasta], por orden, con las columnas de ``ESQUEMA``."""
    filas = con.execute(
        f"SELECT ts, price FROM prices WHERE {_ES} AND ts > %s AND ts <= %s ORDER BY ts",
        (*serie.clave, desde, hasta),
    ).fetchall()
    return pl.DataFrame(filas, schema=ESQUEMA, orient="row")


@dataclass(frozen=True)
class Resumen:
    precios: int
    esperados: int
    primero: datetime | None
    ultimo: datetime | None
    huecos: list[tuple[datetime, datetime]]
    """Los ratos sin ningún precio, también al principio y al final."""


def resumir(
    tabla: pl.DataFrame,
    desde: datetime,
    hasta: datetime,
    cada: timedelta,
    hueco: timedelta = HUECO,
) -> Resumen:
    """Qué hay en ``tabla``, los precios de (desde, hasta], si tocaba uno ``cada`` tanto.

    Un hueco es un rato de más de ``hueco`` sin precio.
    """
    momentos: list[datetime] = tabla["ts"].to_list()
    limites = [desde, *momentos, hasta]
    return Resumen(
        precios=len(momentos),
        esperados=(hasta - desde) // cada,
        primero=momentos[0] if momentos else None,
        ultimo=momentos[-1] if momentos else None,
        huecos=[(a, b) for a, b in pairwise(limites) if b - a > hueco],
    )


def ver_resumen(nombre: str, r: Resumen, a_la_vista: int = 5) -> str:
    """Una línea con el resumen y otra por cada uno de los huecos más largos."""

    def hora(t: datetime | None) -> str:
        return f"{t:%Y-%m-%d %H:%M}" if t else "-" * 16

    lineas = [
        f"{nombre:30}{r.precios:>9,}{r.precios / r.esperados:>8.1%}"
        f"  {hora(r.primero)}  {hora(r.ultimo)}  {len(r.huecos)}"
    ]
    mayores = sorted(r.huecos, key=lambda h: h[0] - h[1])[:a_la_vista]
    lineas += [f"{'':12}{hora(a)} a {hora(b)} ({b - a})" for a, b in mayores]
    return "\n".join(lineas)


def cabecera(huecos: str = "huecos > 1 h") -> str:
    return f"{'':30}{'precios':>9}{'hay':>8}  desde             hasta             {huecos}"
