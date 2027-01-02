"""La liquidez de los DEX, con KyberSwap y los oráculos de mentira."""

import threading
import time
from collections.abc import Callable
from dataclasses import replace

import httpx
import pytest
from ayudas import nodo_falso, palabra

from vigia.cartera import Mercado
from vigia.liquidez import ESCALA, KyberSwap, Liquidez, medir
from vigia.risk import estres
from vigia.risk.salud import ESCALA_ORACULO_MORPHO, WAD

ETH, BTC, DOLAR, EURO = (bytes([i]) * 20 for i in range(1, 5))
PRECIO = 2_000 * 10**6 * ESCALA_ORACULO_MORPHO // 10**18
"""Un ETH (18 decimales) vale 2.000 dólares (6 decimales)."""

Respuesta = Callable[[httpx.Request], httpx.Response]


def kyber(responder: Respuesta, esperas: list[float] | None = None) -> KyberSwap:
    apuntar = [] if esperas is None else esperas
    return KyberSwap(espera=apuntar.append, transport=httpx.MockTransport(responder))


def da(cantidad: int) -> httpx.Response:
    return httpx.Response(
        200, json={"code": 0, "data": {"routeSummary": {"amountOut": f"{cantidad}"}}}
    )


def error(codigo: int) -> httpx.Response:
    return httpx.Response(400, json={"code": codigo, "message": "…"})


def mercado(garantia: bytes = ETH, prestado: bytes = DOLAR, usd: float = 1.0) -> Mercado:
    """Al 86 %. El oráculo de la cartera dice 1.000 dólares, un precio ya viejo."""
    return Mercado(
        garantia + prestado[:12], "", garantia, prestado, [(10**18, 1_600 * 10**6)],
        PRECIO // 2, 86 * WAD // 100, 6, usd, "0x" + "0a" * 20,
    )  # fmt: skip


ORACULO = nodo_falso(lambda _contrato, _datos: "0x" + palabra(PRECIO))


# ------------------------------------------------------------------------------- la curva de ventas


def test_hasta_donde_aguanta() -> None:
    """Justo con un 2 % de pérdida aún vale."""
    curva = Liquidez({100_000: 99_900.0, 300_000: 294_000.0, 1_000_000: 700_000.0})
    assert curva.profundidad == 300_000
    assert curva.maximo == 700_000
    assert Liquidez({10_000: 9_799.0}).profundidad == 0
    assert (Liquidez({}).profundidad, Liquidez({}).maximo) == (0, 0)


def test_lo_que_se_cobra_si_se_vende_de_golpe() -> None:
    curva = Liquidez({100_000: 100_000.0, 300_000: 260_000.0, 1_000_000: 250_000.0})
    assert curva.parte(0) == curva.parte(50_000) == curva.parte(100_000) == 1
    assert curva.parte(200_000) == pytest.approx(180 / 200)  # a mitad de camino entre 100 y 260
    assert curva.parte(1_000_000) == pytest.approx(0.26)  # vender más no puede dar menos
    assert curva.parte(26_000_000) == pytest.approx(0.01)  # ni se cuenta con que dé más
    assert Liquidez({10_000: 0.0}).parte(5_000) == 0
    desordenada = Liquidez({300_000: 260_000.0, 1_000_000: 250_000.0, 100_000: 100_000.0})
    assert desordenada.parte(200_000) == curva.parte(200_000)  # se pregunta por mitades


def test_cobrar_mas_que_el_oraculo_no_lo_ganan_los_prestamistas() -> None:
    parte = Liquidez({10_000: 11_000.0}).parte(10_000)
    assert parte == pytest.approx(1.1)
    assert mercado().incobrable_vendiendo(-2_000, parte) == mercado().incobrable_vendiendo(
        -2_000, 1
    )


# -------------------------------------------------------------------------------- lo que se pierde


def test_el_oraculo_decide_a_quien_y_la_venta_cuanto() -> None:
    """Con 1.000 de garantía y un LLTV del 86 %, el límite son 860; el LIF es 1/0,958."""
    precio, lltv = ESCALA_ORACULO_MORPHO, 86 * WAD // 100
    assert estres.incobrable(1_000, 900, precio, lltv) == 0
    assert (
        estres.incobrable(1_000, 900, precio, lltv, precio // 2) == 900 - 480
    )  # 479 y pico, hacia arriba
    assert estres.incobrable(1_000, 860, precio, lltv, precio // 2) == 0  # no se puede liquidar
    posiciones = [(1_000, 900), (1_000, 860), (500, 450)]
    assert estres.deuda_incobrable(posiciones, precio, lltv, 0) == 900 + 450
    assert estres.garantia_en_riesgo(posiciones, precio, lltv) == 1_000 + 500


def test_un_mercado_en_dolares() -> None:
    """1 ETH a 1.000 y 1.600 de deuda, a 0,5 $. Con un -20 % y cobrando la mitad: 400 · 0,958."""
    m = mercado(usd=0.5)
    assert m.a_vender(0) == 500
    assert m.a_vender(-2_000) == 400
    assert m.incobrable_vendiendo(-2_000, 1) == pytest.approx(m.uniforme(-2_000).incobrable)
    assert m.incobrable_vendiendo(-2_000, 0.5) == pytest.approx((1_600 - 383.2) * 0.5)
    sano = replace(m, posiciones=[(10**18, 600 * 10**6)])  # el límite es 688: no se liquida
    assert sano.incobrable_vendiendo(-2_000, 0.5) == 0


# --------------------------------------------------------------------------------------- KyberSwap


def test_pide_el_precio_de_una_venta() -> None:
    pedidas = []

    def responder(r: httpx.Request) -> httpx.Response:
        pedidas.append(r)
        return da(1_990)

    assert kyber(responder).vender(ETH, DOLAR, 10**18) == 1_990
    [r] = pedidas
    assert r.method == "GET"
    assert dict(r.url.params) == {
        "tokenIn": "0x" + "01" * 20, "tokenOut": "0x" + "03" * 20, "amountIn": str(10**18),
    }  # fmt: skip


def test_no_pasa_de_veinte_cada_diez_segundos() -> None:
    """El reloj es el de verdad, pero no se duerme: la número 21 espera 10 segundos."""
    esperas: list[float] = []
    cliente = kyber(lambda _: da(1), esperas)
    for _ in range(21):
        cliente.vender(ETH, DOLAR, 1)
    assert esperas[-1] == pytest.approx(10, abs=1)


@pytest.mark.parametrize("codigo", [4008, 4010, 4011])
def test_sin_ruta_no_se_cobra_nada(codigo: int) -> None:
    assert kyber(lambda _: error(codigo)).vender(ETH, DOLAR, 1) == 0


def test_si_esta_saturado_espera_y_vuelve_a_preguntar(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un 429 no es que no haya liquidez."""
    monkeypatch.setattr(KyberSwap, "CADA", 0)  # solo las esperas de los reintentos
    respuestas = [httpx.Response(429), httpx.Response(503), da(7)]
    esperas: list[float] = []
    assert kyber(lambda _: respuestas.pop(0), esperas).vender(ETH, DOLAR, 1) == 7
    assert esperas == [2, 4]


@pytest.mark.parametrize(
    "respuesta",
    [
        httpx.Response(429),
        error(4001),  # pregunta mal hecha
        httpx.Response(200, json={"code": 0}),
        httpx.Response(200, text="<html>"),
        httpx.Response(403, json=[]),
    ],
)
def test_si_no_se_entiende_la_respuesta_es_un_error(respuesta: httpx.Response) -> None:
    with pytest.raises(RuntimeError, match="KyberSwap"):
        kyber(lambda _: respuesta).vender(ETH, DOLAR, 1)


def test_pasado_el_plazo_no_pregunta_mas() -> None:
    """Lo que ya se sabe se conserva, y lo demás queda sin saber. BTC espera a que acabe ETH."""
    acabado = threading.Event()
    plazos = []

    def responder(r: httpx.Request) -> httpx.Response:
        plazos.append(r.extensions["timeout"])
        if r.url.params["tokenIn"] == f"0x{BTC.hex()}":
            assert acabado.wait(5)
            cliente.hasta = 0
        elif r.url.params["amountIn"] == str(3_000_000 * 10**18 // 2_000):  # la última
            acabado.set()
        return error(4008)

    cliente = kyber(responder)
    cliente.hasta = time.monotonic() + 9
    medida = medir([mercado(), mercado(BTC)], ORACULO, cliente)
    assert medida[BTC, DOLAR] is None
    assert medida[ETH, DOLAR] == Liquidez({10_000: 0, 30_000: 0, 300_000: 0, 3_000_000: 0})
    assert len(plazos) == 4 + 1
    assert all(t["connect"] <= 3 and t["read"] <= 3 for t in plazos)
    turno = cliente.turnos.siguiente
    assert medir([mercado()], ORACULO, cliente) == {(ETH, DOLAR): None}
    assert cliente.turnos.siguiente == turno  # ni siquiera espera su turno


def test_reintentar_no_pasa_del_plazo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(KyberSwap, "CADA", 0)
    esperas: list[float] = []
    cliente = kyber(lambda _: httpx.Response(503), esperas)
    cliente.hasta = time.monotonic() + 3
    with pytest.raises(RuntimeError, match="KyberSwap"):
        cliente.vender(ETH, DOLAR, 1)
    assert esperas == [2, pytest.approx(3, abs=0.5), pytest.approx(3, abs=0.5)]


def test_sin_red_tambien_es_un_error() -> None:
    def caida(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin red", request=r)

    with pytest.raises(RuntimeError, match="fallo de red"):
        kyber(caida).vender(ETH, DOLAR, 1)


# -------------------------------------------------------------------------------------- cada par


def fondo(hay: float) -> tuple[Respuesta, list[float]]:
    """Cambia a 2.000 dólares por ETH hasta que se acaban los ``hay`` dólares que tiene."""
    pedidas: list[float] = []

    def responder(r: httpx.Request) -> httpx.Response:
        valor = int(r.url.params["amountIn"]) / 10**18 * 2_000
        pedidas.append(valor)
        return da(int(min(valor, hay) * 10**6))

    return responder, pedidas


@pytest.mark.parametrize("hasta", [0, *ESCALA])
def test_encuentra_hasta_donde_aguanta_con_tres_preguntas(hasta: int) -> None:
    """Con el precio del oráculo de ahora, no con el de la cartera."""
    responder, pedidas = fondo(hasta)
    curva = medir([mercado()], ORACULO, kyber(responder))[ETH, DOLAR]
    assert curva is not None
    assert curva.profundidad == hasta
    assert len(pedidas) == (3 if hasta >= 300_000 else 4)
    assert set(curva.ventas) == {round(x) for x in pedidas}


def test_con_poco_fondo_tambien_se_pregunta_por_una_venta_grande() -> None:
    """Un fondo de 5 millones por lado (x · y = k): aguanta 100.000 $, pero por 3 M$ da 1,875."""
    responder = lambda r: da(  # noqa: E731
        int(5e6 * 10**6 * (v := int(r.url.params["amountIn"]) / 10**18 * 2_000) / (5e6 + v))
    )
    curva = medir([mercado()], ORACULO, kyber(responder))[ETH, DOLAR]
    assert curva is not None
    assert curva.profundidad == 100_000
    assert curva.parte(3_000_000) == pytest.approx(0.625)


def test_la_escala_va_en_dolares_aunque_se_preste_otra_cosa() -> None:
    """Lo prestado vale 2 $: por 300.000 $ se venden 75 ETH."""
    responder, pedidas = fondo(10**9)
    curva = medir([mercado(usd=2.0)], ORACULO, kyber(responder))[ETH, DOLAR]
    assert pedidas[0] == pytest.approx(150_000)
    assert curva is not None
    assert curva.ventas[300_000] == pytest.approx(300_000)


def test_una_vez_por_par_y_sin_saberlo_none() -> None:
    """El de BTC no contesta, y los demás salen igual. Los dos de ETH por dólares, una vez."""
    pedidas = []

    def responder(r: httpx.Request) -> httpx.Response:
        pedidas.append(r.url.params["tokenIn"])
        return error(4001) if r.url.params["tokenIn"] == f"0x{BTC.hex()}" else error(4008)

    mercados = [mercado(), mercado(BTC), mercado(), mercado(ETH, EURO)]
    medida = medir(mercados, ORACULO, kyber(responder))
    assert list(medida) == [(ETH, DOLAR), (BTC, DOLAR), (ETH, EURO)]
    assert medida[BTC, DOLAR] is None
    assert medida[ETH, DOLAR] == Liquidez({10_000: 0, 30_000: 0, 300_000: 0, 3_000_000: 0})
    assert len(pedidas) == 4 + 1 + 4


@pytest.mark.parametrize("respuesta", [None, "0x" + palabra(0)])
def test_con_el_oraculo_roto_no_se_sabe(respuesta: str | None) -> None:
    roto = nodo_falso(lambda _contrato, _datos: respuesta)
    assert medir([mercado()], roto, kyber(lambda _: da(1))) == {(ETH, DOLAR): None}
