"""La tabla de precios: resumen de una serie y lectura por tramos."""

from datetime import UTC, datetime, timedelta

import polars as pl

from vigia import series
from vigia.bd import Conexion
from vigia.series import Serie

T0 = datetime(2025, 3, 1, tzinfo=UTC)
S0 = int(T0.timestamp())
CADA = timedelta(minutes=5)
BTC = Serie("BTC-USD", "coinbase")


def tabla(minutos: list[int]) -> pl.DataFrame:
    filas = [(T0 + timedelta(minutes=m), 1.0) for m in minutos]
    return pl.DataFrame(filas, schema=series.ESQUEMA, orient="row")


def test_resumen_con_los_huecos_de_mas_de_una_hora() -> None:
    hasta = T0 + timedelta(hours=6)
    # De 02:00 a 03:00 y de 04:00 a 04:30: faltan el principio, justo una hora, y el final
    r = series.resumir(tabla([*range(120, 181, 5), *range(240, 271, 5)]), T0, hasta, CADA)
    assert (r.precios, r.esperados) == (20, 72)
    assert (r.primero, r.ultimo) == (T0 + timedelta(hours=2), T0 + timedelta(hours=4, minutes=30))
    assert r.huecos == [
        (T0, T0 + timedelta(hours=2)),
        (T0 + timedelta(hours=4, minutes=30), hasta),
    ]


def test_se_puede_pedir_que_cuente_huecos_mas_cortos() -> None:
    r = series.resumir(tabla([5, 10, 20]), T0, T0 + timedelta(minutes=20), CADA, hueco=CADA)
    assert r.huecos == [(T0 + timedelta(minutes=10), T0 + timedelta(minutes=20))]


def test_borrar_quita_solo_esas_horas_de_esa_serie(con: Conexion) -> None:
    otra = Serie("BTC-USD", "binance")
    for serie in (BTC, otra):
        series.guardar(con, serie, {S0: 1.0, S0 + 300: 2.0, S0 + 600: 3.0})
    assert series.borrar(con, BTC, {S0, S0 + 600, S0 + 900}) == 2
    assert series.borrar(con, BTC, set()) == 0
    antes = T0 - CADA
    assert series.leer(con, BTC, antes, T0 + timedelta(hours=1))["precio"].to_list() == [2.0]
    assert len(series.leer(con, otra, antes, T0 + timedelta(hours=1))) == 3


def test_resumen_sin_nada() -> None:
    hasta = T0 + timedelta(days=1)
    r = series.resumir(tabla([]), T0, hasta, CADA)
    assert r == series.Resumen(0, 288, None, None, [(T0, hasta)])
    assert "(1 day, 0:00:00)" in series.ver_resumen("BTC", r)


def test_se_ensenan_los_huecos_mas_largos() -> None:
    r = series.resumir(tabla([60, 180, 420, 485]), T0, T0 + timedelta(minutes=490), CADA)
    lineas = series.ver_resumen("BTC", r, a_la_vista=2).splitlines()
    assert lineas[0].split()[-1] == "3"
    assert [x.split("(")[1] for x in lineas[1:]] == ["4:00:00)", "2:00:00)"]


def test_se_lee_solo_esa_serie_y_ese_tramo_por_orden(con: Conexion) -> None:
    dos = 2 * 300
    series.guardar(con, BTC, {S0 + dos: 3.0, S0 + 300: 2.0, S0: 1.0, S0 + 900: 4.0})
    for otra in (
        Serie("BTC-USD", "binance"),
        Serie("ETH-USD", "coinbase"),
        Serie("BTC-USD", "coinbase", red=8453),
    ):
        series.guardar(con, otra, {S0 + 300: 9.0, S0 + 9000: 9.0})
    leida = series.leer(con, BTC, T0, T0 + timedelta(minutes=10))
    assert leida.rows() == [(T0 + timedelta(minutes=5), 2.0), (T0 + timedelta(minutes=10), 3.0)]
    assert leida.schema == series.ESQUEMA
    assert series.leer(con, Serie("nada", "x"), T0, T0).schema == series.ESQUEMA
    assert series.ultimo(con, BTC) == T0 + timedelta(minutes=15)
