"""El precio en dólares de cada garantía: bolsa por tipo de cambio, sin mirar al futuro."""

from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from vigia import cotizaciones as K
from vigia import series, tasas
from vigia.bd import Conexion
from vigia.series import Serie

T0 = datetime(2025, 3, 1, tzinfo=UTC)
S0 = int(T0.timestamp())
ETH = Serie("ETH-USD", "coinbase")
USDC = Serie("USDC-USDT", "binance")
USDT = Serie("USDT-USD", "coinbase")
ETH_USDT, USDT_USD = K.RESPALDO[ETH]
WSTETH = Serie("wstETH-ETH", "0xaa", 8453)


def pon(con: Conexion, serie: Serie, **precios: float) -> None:
    """``m10=5.0``: a los 10 minutos de ``T0``, un precio de 5. ``a10``: 10 minutos antes."""
    minutos = {int(k[1:]) * (1 if k[0] == "m" else -1): v for k, v in precios.items()}
    series.guardar(con, serie, {S0 + m * 60: v for m, v in minutos.items()})


def precios(con: Conexion, receta: K.Receta, minutos: int) -> dict[int, float]:
    tabla = K.en_dolares(con, receta, T0, T0 + timedelta(minutes=minutos))
    assert tabla.schema == series.ESQUEMA
    return {int((ts - T0).total_seconds() // 60): v for ts, v in tabla.rows()}


def test_es_el_precio_de_la_bolsa_por_la_tasa(con: Conexion) -> None:
    pon(con, ETH, m5=2000.0, m10=2100.0, m15=2200.0)
    pon(con, WSTETH, a30=1.2, m10=1.25)
    receta = K.Receta("wstETH", (WSTETH, ETH))
    # A los 5 minutos aún vale la tasa de antes; la de los 10 ya se conoce a los 10
    assert precios(con, receta, 15) == pytest.approx({5: 2400.0, 10: 2625.0, 15: 2750.0})


def test_varios_pares_se_multiplican(con: Conexion) -> None:
    pon(con, USDC, m5=0.999)
    pon(con, USDT, m5=1.001)
    assert precios(con, K.Receta("USDC", (USDC, USDT)), 5) == pytest.approx({5: 0.999 * 1.001})


def test_un_precio_viejo_vale_una_hora_y_una_tasa_dos(con: Conexion) -> None:
    pon(con, ETH, m5=2000.0, m200=2000.0)
    pon(con, WSTETH, a50=1.0)
    solo_eth = precios(con, K.Receta("WETH", (ETH,)), 205)
    assert list(solo_eth) == [*range(5, 66, 5), 200, 205]
    solo_tasa = precios(con, K.Receta("mGLO", (WSTETH,)), 205)
    assert list(solo_tasa) == list(range(5, 71, 5))


def test_nunca_se_usa_un_precio_posterior(con: Conexion) -> None:
    pon(con, ETH, m10=2000.0)
    assert precios(con, K.Receta("WETH", (ETH,)), 5) == {}
    # Y lo que llega después no cambia lo que ya se había calculado
    antes = precios(con, K.Receta("WETH", (ETH,)), 15)
    pon(con, ETH, m20=9999.0)
    despues = precios(con, K.Receta("WETH", (ETH,)), 20)
    assert antes == {10: 2000.0, 15: 2000.0} and despues == antes | {20: 9999.0}


def test_si_a_coinbase_le_falta_una_vela_se_usa_la_de_binance_en_dolares(con: Conexion) -> None:
    pon(con, ETH, m5=2000.0, m20=2400.0)
    pon(con, ETH_USDT, m5=1.0, m10=2100.0, m15=2200.0, m20=1.0)
    pon(con, USDT_USD, a60=0.5, m15=1.01)
    # Donde hay vela de Coinbase, manda. El cambio es el que se conocía a cada hora
    esperados = {5: 2000.0, 10: 1050.0, 15: 2222.0, 20: 2400.0}
    assert precios(con, K.Receta("WETH", (ETH,)), 20) == pytest.approx(esperados)
    pon(con, WSTETH, a30=2.0)
    dobles = {m: 2 * p for m, p in esperados.items()}
    assert precios(con, K.Receta("wstETH", (WSTETH, ETH)), 20) == pytest.approx(dobles)


def test_el_respaldo_tambien_caduca(con: Conexion) -> None:
    """Un precio de Binance vale una hora, como los demás, y sin el cambio a dólares, ninguna."""
    weth = K.Receta("WETH", (ETH,))
    pon(con, ETH_USDT, m5=2000.0, m10=2000.0, m15=2000.0, m200=2000.0)
    assert precios(con, weth, 205) == {}
    pon(con, USDT_USD, a110=1.0)  # a los 15 minutos ya es demasiado viejo
    assert list(precios(con, weth, 205)) == list(range(5, 71, 5))


def test_un_respaldo_sin_cambio_a_dolares_no_tapa_el_ultimo_precio_de_coinbase(
    con: Conexion,
) -> None:
    pon(con, ETH, m5=2000.0)
    pon(con, ETH_USDT, m10=2100.0)
    assert precios(con, K.Receta("WETH", (ETH,)), 15) == {5: 2000.0, 10: 2000.0, 15: 2000.0}


def test_cada_respaldo_es_el_mismo_activo_en_otra_bolsa_y_acaba_en_dolares() -> None:
    assert {s.nombre for s in K.RESPALDO} == {"ETH-USD", "BTC-USD"}
    for serie, (par, moneda) in K.RESPALDO.items():
        activo, usdt = par.nombre.split("-")
        assert serie.nombre == f"{activo}-USD" and moneda.nombre == f"{usdt}-USD"
        assert (serie.fuente, par.fuente, moneda.red) == ("coinbase", "binance", 8453)


def test_un_tramo_vacio(con: Conexion) -> None:
    assert precios(con, K.Receta("WETH", (ETH,)), 0) == {}


def test_hay_receta_para_los_17_colaterales() -> None:
    assert len(K.RECETAS) == len({r.simbolo for r in K.RECETAS.values()}) == 17
    for direccion, r in K.RECETAS.items():
        assert direccion == direccion.lower() and len(direccion) == 42
        # Las monedas encadenan: del símbolo, o del activo que envuelve, a dólares
        tramos = [s.nombre.rsplit("-", 1) for s in r.pasos]
        for (_, moneda), (activo, _) in pairwise(tramos):
            assert moneda == activo
        assert tramos[0][0] in (
            r.simbolo,
            r.simbolo.removeprefix("cb"),
            r.simbolo.removeprefix("W"),
        )
        assert tramos[-1][1] == "USD"


def test_cada_tasa_se_usa_y_en_una_moneda_no_se_mira_una_sola_bolsa() -> None:
    pasos = {s for r in K.RECETAS.values() for s in r.pasos}
    assert {t.serie for t in tasas.TASAS} <= pasos
    assert {s.nombre for s in pasos if s.red == series.SIN_RED} == {
        "ETH-USD",
        "BTC-USD",
        "XRP-USDT",
    }
