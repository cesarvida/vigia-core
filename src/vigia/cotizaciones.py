"""El precio en dólares de cada garantía, cada 5 minutos.

Se compone como lo hacen los oráculos de los mercados: el precio del activo de base en una bolsa
(ETH, BTC…) por el tipo de cambio de la cadena. Un wstETH vale lo que cueste el ETH por 1,25.

No es el precio al que se cambia el token en un mercado, que en un pánico puede ser bastante menor.
Es a propósito: las liquidaciones las decide el oráculo. Tampoco se imitan sus retoques: ni el tope
que Aave pone a algunos precios, ni el descuento fijo de los mercados de mGLO.

Si a Coinbase le falta una vela de ETH o de BTC, se usa la de Binance: ver ``RESPALDO``.

Sirve para medir cómo se mueve cada garantía. Para saber si una posición es liquidable hay que leer
el oráculo de su mercado, que puede ser otro. Pasa con cbETH: este es el precio de Aave, y los
mercados de Morpho contra USDC usan el de mercado, que a finales de 2025 estuvo un 1 % por debajo.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

import polars as pl

from vigia import series, tasas, velas
from vigia.bd import Conexion
from vigia.series import Serie

CADA = timedelta(seconds=velas.VELA)
ANTIGUEDAD_VELA = timedelta(hours=1)
"""Hasta cuándo vale un precio de bolsa si no llega otro."""
ANTIGUEDAD_TASA = timedelta(hours=2)
"""Una tasa se lee cada hora y apenas cambia: se tolera que falte una lectura."""


@dataclass(frozen=True)
class Receta:
    simbolo: str
    pasos: tuple[Serie, ...]
    """Lo que se multiplica, en cadena: de wstETH a ETH y de ETH a dólares."""


def _par(bolsa: velas.Bolsa, nombre: str) -> Serie:
    par = velas.Par(bolsa, nombre)
    assert par in velas.PARES
    return par.serie


_ETH = _par("coinbase", "ETH-USD")
_BTC = _par("coinbase", "BTC-USD")
_TASA = {t.nombre: t.serie for t in tasas.TASAS}
_USDC = _TASA["USDC-USD"]

RESPALDO = {
    _ETH: (_par("binance", "ETH-USDT"), _TASA["USDT-USD"]),
    _BTC: (_par("binance", "BTC-USDT"), _TASA["USDT-USD"]),
}
"""Para cada par, el de otra bolsa que cubre las velas que le falten, y lo que lo pasa a dólares.

A Coinbase solo le faltan por cortes suyos, siete ratos entre enero de 2025 y diciembre de 2026,
el más largo de casi 6 horas. Lo normal es que los dos precios difieran en 1,3 puntos básicos.
El precio de Binance se pasa a dólares al cerrar su vela y, como los demás, vale una hora.
"""

RECETAS = {
    "0x4200000000000000000000000000000000000006": Receta("WETH", (_ETH,)),
    "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": Receta("cbBTC", (_BTC,)),
    # Con Binance: el 10-oct-2025, XRP-USD estuvo en Coinbase 20 minutos un 20 % por encima del
    # oráculo.
    "0xcb585250f852c6c6bf90434ab21a00f02833a4af": Receta(
        "cbXRP", (_par("binance", "XRP-USDT"), _TASA["USDT-USD"])
    ),
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": Receta("USDC", (_USDC,)),
    "0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42": Receta("EURC", (_TASA["EURC-USD"],)),
    "0x04c0599ae5a44757c0af6f9ec3b93da8976c150a": Receta("weETH", (_TASA["weETH-ETH"], _ETH)),
    "0xc1cba3fcea344f92d9239c08c0568f6f2f0ee452": Receta("wstETH", (_TASA["wstETH-ETH"], _ETH)),
    "0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22": Receta("cbETH", (_TASA["cbETH-ETH"], _ETH)),
    "0xedfa23602d0ec14714057867a78d01e94176bea0": Receta("wrsETH", (_TASA["wrsETH-ETH"], _ETH)),
    "0xcb327b99ff831bf8223cced12b1338ff3aa322ff": Receta("bsdETH", (_TASA["bsdETH-ETH"], _ETH)),
    "0x7fcd174e80f264448ebee8c88a7c4476aaf58ea6": Receta(
        "wsuperOETHb", (_TASA["wsuperOETHb-ETH"], _ETH)
    ),
    "0xecac9c5f704e954931349da37f60e39f515c11c1": Receta("LBTC", (_TASA["LBTC-BTC"], _BTC)),
    "0x5d746848005507da0b1717c137a10c30ad9ee307": Receta(
        "PT-LBTC-29MAY2025", (_TASA["PT-LBTC-29MAY2025-BTC"], _BTC)
    ),
    "0x660975730059246a68521a3e2fbd4740173100f5": Receta(
        "syrupUSDC", (_TASA["syrupUSDC-USDC"], _USDC)
    ),
    "0x5d3a1ff2b6bab83b63cd9ad0787074081a52ef34": Receta("USDe", (_TASA["USDe-USDC"], _USDC)),
    "0xfcc9cc1209651ed8867332d6f664cf82743a2584": Receta("mGLO", (_TASA["mGLO-USD"],)),
    "0xec443e7e0e745348e500084892c89218b3ba4683": Receta(
        "PT-USR-24APR2025", (_TASA["PT-USR-24APR2025-USD"],)
    ),
}
"""Por dirección. Son los 17 colaterales de ``colaterales.py``."""


def _multiplicar(tabla: pl.DataFrame, datos: pl.DataFrame, antiguedad: timedelta) -> pl.DataFrame:
    """Cada precio de ``tabla`` por el último de ``datos`` conocido a esa hora, si no es viejo."""
    partes = datos.rename({"precio": "parte"})
    tabla = tabla.join_asof(partes, on="ts", strategy="backward", tolerance=antiguedad)
    return tabla.select("ts", precio=pl.col("precio") * pl.col("parte")).drop_nulls()


def _leer(con: Conexion, serie: Serie, desde: datetime, hasta: datetime) -> pl.DataFrame:
    """Los precios de ``serie`` en (desde, hasta] y, donde le falte una vela, los del respaldo."""
    datos = series.leer(con, serie, desde, hasta)
    if serie not in RESPALDO:
        return datos
    par, moneda = RESPALDO[serie]
    cambio = series.leer(con, moneda, desde - ANTIGUEDAD_TASA, hasta)
    otra = _multiplicar(series.leer(con, par, desde, hasta), cambio, ANTIGUEDAD_TASA)
    return pl.concat([datos, otra.join(datos, on="ts", how="anti")]).sort("ts")


def en_dolares(con: Conexion, receta: Receta, desde: datetime, hasta: datetime) -> pl.DataFrame:
    """Un precio cada 5 minutos de (desde, hasta], con las columnas de ``series.ESQUEMA``.

    Cada uno sale solo de lo que ya se conocía a esa hora. Si algún dato es demasiado viejo, esa
    fila falta: entre dos filas seguidas pueden pasar más de 5 minutos. ``desde`` tiene que ser
    múltiplo de 5 minutos.
    """
    tabla = pl.DataFrame(
        {"ts": pl.datetime_range(desde + CADA, hasta, CADA, time_zone="UTC", eager=True)}
        if desde + CADA <= hasta
        else {"ts": []},
        schema={"ts": series.ESQUEMA["ts"]},
    ).with_columns(precio=pl.lit(1.0))
    for serie in receta.pasos:
        antiguedad = ANTIGUEDAD_VELA if serie.red == series.SIN_RED else ANTIGUEDAD_TASA
        # Desde un poco antes: el primer precio puede ser anterior a ``desde``
        datos = _leer(con, serie, desde - antiguedad, hasta)
        tabla = _multiplicar(tabla, datos, antiguedad)
    return tabla
