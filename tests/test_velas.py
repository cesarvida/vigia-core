"""Velas de 5 minutos: qué se pide, qué se guarda y cómo se sigue tras un corte."""

import math
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from ayudas import guion

from vigia import config
from vigia import velas as V
from vigia.bd import Conexion

BTC = V.Par("coinbase", "BTC-USD")
T0 = datetime(2025, 3, 1, tzinfo=UTC)
S0 = int(T0.timestamp())


def ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp())


def responde(
    *respuestas: httpx.Response | Exception,
) -> tuple[httpx.MockTransport, list[httpx.URL]]:
    """Da una respuesta por petición, en orden, y apunta lo que se ha pedido."""
    pedidas: list[httpx.URL] = []

    def servir(peticion: httpx.Request) -> httpx.Response:
        r = respuestas[len(pedidas)]
        pedidas.append(peticion.url)
        if isinstance(r, Exception):
            raise r
        return r

    return httpx.MockTransport(servir), pedidas


def bolsa(precio: Callable[[int], float | None]) -> tuple[V.Coinbase, list[tuple[int, int]]]:
    """Una Coinbase de mentira, con el precio de cada vela. Apunta las ventanas pedidas."""
    ventanas: list[tuple[int, int]] = []

    def servir(peticion: httpx.Request) -> httpx.Response:
        p = peticion.url.params
        a, b = ts(p["start"]), ts(p["end"])
        ventanas.append((a, b))
        assert (b - a) // V.VELA + 1 <= 300  # Coinbase rechaza las peticiones más largas
        filas = [[t, 1, 9, 5, x, 7] for t in range(a, b + 1, V.VELA) if (x := precio(t))]
        filas += [[t, 1, 9, 5, -1, 7] for t in (a - V.VELA, b + V.VELA)]  # de fuera: no cuentan
        return httpx.Response(200, json=filas[::-1])  # las da de la más nueva a la más vieja

    return V.Coinbase(espera=lambda _: None, transport=httpx.MockTransport(servir)), ventanas


def guardadas(con: Conexion, par: V.Par = BTC) -> dict[datetime, float]:
    return dict(
        con.execute(
            "SELECT ts, price FROM prices WHERE asset = %s AND source = %s AND chain_id = 0"
            " ORDER BY ts",
            (par.nombre, par.bolsa),
        ).fetchall()
    )


# --- Lo que se pide y se entiende de cada bolsa ---


def test_coinbase_se_queda_con_el_cierre() -> None:
    fila = [S0, 10.0, 40.0, 20.0, 30.0, 5.5]  # apertura, mínimo, máximo, primero, último, volumen
    transporte, pedidas = responde(httpx.Response(200, json=[fila]))
    cierres = V.Coinbase(transport=transporte).cierres("BTC-USD", S0, S0 + 300 * V.VELA)
    assert cierres == {S0: 30.0}
    assert pedidas[0].path == "/products/BTC-USD/candles"
    assert dict(pedidas[0].params) == {
        "granularity": "300",
        "start": "2025-03-01T00:00:00Z",
        "end": "2025-03-02T00:55:00Z",  # incluida: son 300 velas, el máximo
    }


def test_binance_se_queda_con_el_cierre_de_las_velas_con_operaciones() -> None:
    def fila(t: int, cierre: str, operaciones: int) -> list[Any]:
        ms = t * 1000
        return [ms, "20", "40", "10", cierre, "5", ms + 299_999, "9", operaciones, "1", "1", "0"]

    filas = [fila(S0, "30.5", 3), fila(S0 + V.VELA, "30.5", 0)]
    transporte, pedidas = responde(httpx.Response(200, json=filas))
    cierres = V.Binance(transport=transporte).cierres("BTC-USDT", S0, S0 + 1000 * V.VELA)
    assert cierres == {S0: 30.5}
    assert dict(pedidas[0].params) == {
        "symbol": "BTCUSDT",
        "interval": "5m",
        "startTime": str(S0 * 1000),
        "endTime": str((S0 + 999 * V.VELA) * 1000),
        "limit": "1000",
    }


# --- Cuando la bolsa falla ---


def test_se_reintenta_y_se_respeta_la_espera_que_pide_la_bolsa() -> None:
    esperas: list[float] = []
    transporte, pedidas = responde(
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.ConnectError("sin red"),  # los 7 segundos eran solo para el intento anterior
        httpx.Response(503),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"message": "NotFound"}),
        httpx.Response(200, json=[[S0, 1, 1, 1, 2, 1]]),
    )
    cliente = V.Coinbase(espera=esperas.append, transport=transporte)
    cliente.turnos = V.Turnos(0)
    assert cliente.cierres("BTC-USD", S0, S0 + V.VELA) == {S0: 2.0}
    assert len(pedidas) == 6
    assert esperas == [7.0, 2.0, 4.0, 8.0, 16.0]


def test_si_no_hay_manera_se_rinde() -> None:
    transporte, pedidas = responde(*[httpx.Response(500)] * 3)
    cliente = V.Coinbase(reintentos=2, espera=lambda _: None, transport=transporte)
    with pytest.raises(RuntimeError, match="tras 2 reintentos: respondió 500"):
        cliente.cierres("BTC-USD", S0, S0 + V.VELA)
    assert len(pedidas) == 3


@pytest.mark.parametrize("codigo", [400, 404, 418])
def test_no_se_insiste_si_la_bolsa_dice_que_no(codigo: int) -> None:
    """El 418 es el bloqueo de Binance: cada petición de más lo alarga."""
    transporte, pedidas = responde(httpx.Response(codigo, text="no"))
    cliente = V.Binance(espera=lambda _: None, transport=transporte)
    with pytest.raises(RuntimeError, match=f"respondió {codigo}: no"):
        cliente.cierres("BTC-USDT", S0, S0 + V.VELA)
    assert len(pedidas) == 1


@pytest.mark.parametrize(
    ("cabecera", "segundos"),
    [(None, 0), ("7", 7), ("999999", 300), ("Wed, 21 Oct 2026 07:28:00 GMT", 0)],
)
def test_retry_after(cabecera: str | None, segundos: float) -> None:
    assert V._segundos(cabecera) == segundos


def test_los_turnos_separan_las_peticiones_de_todos_los_hilos() -> None:
    esperas: list[float] = []
    turnos = V.Turnos(0.5, reloj=lambda: 100.0, espera=esperas.append)
    hilos = [threading.Thread(target=turnos.esperar) for _ in range(5)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert sorted(esperas) == [0.5, 1.0, 1.5, 2.0]  # el primero no espera


def test_cada_peticion_espera_su_turno() -> None:
    esperas: list[float] = []
    transporte, _ = responde(*[httpx.Response(200, json=[])] * 3)
    cliente = V.Binance(espera=esperas.append, transport=transporte)
    cliente.turnos.reloj = lambda: 100.0
    for _ in range(3):
        cliente.cierres("BTC-USDT", S0, S0 + V.VELA)
    assert esperas == [0.125, 0.25]


def test_un_rato_sin_pedir_no_acumula_turnos() -> None:
    reloj = iter([0.0, 100.0, 100.0])
    esperas: list[float] = []
    turnos = V.Turnos(0.5, reloj=lambda: next(reloj), espera=esperas.append)
    for _ in range(3):
        turnos.esperar()
    assert esperas == [0.5]


# --- Velas que no pueden ser ---


def test_se_quitan_las_velas_de_fuera_de_la_ventana() -> None:
    cierres = {S0 - V.VELA: 1.0, S0: 2.0, S0 + V.VELA: 3.0, S0 + 2 * V.VELA: 4.0}
    assert V.comprobar(cierres, S0, S0 + 2 * V.VELA) == {S0: 2.0, S0 + V.VELA: 3.0}


@pytest.mark.parametrize(
    ("desfase", "precio"), [(1, 5.0), (0, 0.0), (0, -1.0), (0, math.nan), (0, math.inf)]
)
def test_una_vela_imposible_lo_para_todo(desfase: int, precio: float) -> None:
    with pytest.raises(RuntimeError, match="vela imposible"):
        V.comprobar({S0 + desfase: precio}, S0, S0 + V.VELA)


# --- Guardar y seguir ---


def test_cada_precio_se_guarda_a_la_hora_a_la_que_se_conoce(con: Conexion) -> None:
    """La vela que abre a las 00:00 se cierra a las 00:05: antes, su cierre no se sabía."""
    assert V.guardar(con, BTC, {S0: 100.0}) == 1
    assert guardadas(con) == {T0 + timedelta(minutes=5): 100.0}


def test_guardar_otra_vez_solo_cambia_lo_que_es_distinto(con: Conexion) -> None:
    V.guardar(con, BTC, {S0: 1.0, S0 + V.VELA: 2.0})
    assert V.guardar(con, BTC, {S0: 1.0, S0 + V.VELA: 2.5, S0 + 2 * V.VELA: 3.0}) == 2
    assert list(guardadas(con).values()) == [1.0, 2.5, 3.0]
    assert V.guardar(con, BTC, {}) == 0


def test_descarga_por_ventanas_sin_dejarse_ni_repetir_velas(con: Conexion) -> None:
    cliente, ventanas = bolsa(lambda t: float(t))
    n = V.descargar(con, cliente, BTC, T0, T0 + timedelta(hours=60))
    # 60 h son 720 velas, pero la última acaba de cerrarse y aún no ha reposado
    assert n == 719
    assert guardadas(con) == {
        datetime.fromtimestamp(S0 + i * V.VELA + V.VELA, UTC): float(S0 + i * V.VELA)
        for i in range(719)
    }
    assert [(b - a) // V.VELA + 1 for a, b in ventanas] == [300, 300, 119]


@pytest.mark.parametrize(("segundos", "velas"), [(299, 0), (359, 0), (360, 1), (659, 1), (660, 2)])
def test_la_vela_abierta_no_se_guarda(con: Conexion, segundos: int, velas: int) -> None:
    cliente, _ = bolsa(lambda t: 1.0)
    assert V.descargar(con, cliente, BTC, T0, T0 + timedelta(seconds=segundos)) == velas


def test_tras_un_corte_sigue_por_donde_iba(con: Conexion) -> None:
    ahora = T0 + timedelta(days=5)
    corte = S0 + 700 * V.VELA

    def se_corta(t: int) -> float:
        if t >= corte:
            raise httpx.ConnectError("sin red")
        return 1.0

    roto, _ = bolsa(se_corta)
    with pytest.raises(RuntimeError, match="no contesta"):
        V.descargar(con, roto, BTC, T0, ahora)
    assert len(guardadas(con)) == 600  # las dos ventanas enteras

    cliente, ventanas = bolsa(lambda t: 1.0)
    assert V.descargar(con, cliente, BTC, T0, ahora) == 5 * 288 - 1 - 600
    ultima = S0 + 600 * V.VELA
    assert ventanas[0][0] == ultima - 86400  # repasa un día y no pide lo anterior
    assert len(guardadas(con)) == 5 * 288 - 1


def test_al_seguir_se_corrige_el_ultimo_dia_y_con_repasar_todo(con: Conexion) -> None:
    ahora = T0 + timedelta(days=3)
    V.descargar(con, bolsa(lambda t: 1.0)[0], BTC, T0, ahora)
    nueva = bolsa(lambda t: 2.0)[0]
    assert V.descargar(con, nueva, BTC, T0, ahora) == 288
    assert V.descargar(con, nueva, BTC, T0, ahora, repasar=True) == 3 * 288 - 1 - 288
    assert set(guardadas(con).values()) == {2.0}


def test_un_rato_sin_operaciones_no_para_la_descarga(con: Conexion) -> None:
    """USDe no cotizó en Binance hasta septiembre de 2025: las primeras ventanas vienen vacías."""
    estreno = S0 + 650 * V.VELA
    cliente, _ = bolsa(lambda t: 1.0 if t >= estreno else None)
    assert V.descargar(con, cliente, BTC, T0, T0 + timedelta(days=3)) == 3 * 288 - 1 - 650


def test_los_pares_no_se_mezclan(con: Conexion) -> None:
    otro = V.Par("binance", "BTC-USD")
    V.guardar(con, otro, {S0 + 10 * 288 * V.VELA: 7.0})
    V.guardar(con, V.Par("coinbase", "ETH-USD"), {S0 + 10 * 288 * V.VELA: 7.0})
    assert V.ultimo(con, BTC) is None
    assert V.descargar(con, bolsa(lambda t: 1.0)[0], BTC, T0, T0 + timedelta(hours=1)) == 11
    assert V.ultimo(con, BTC) == T0 + timedelta(minutes=55)
    assert list(guardadas(con, otro).values()) == [7.0]


def test_una_vela_imposible_no_llega_a_la_base_de_datos(con: Conexion) -> None:
    cliente, _ = bolsa(lambda t: 1.0 if t < S0 + 400 * V.VELA else -1.0)
    with pytest.raises(RuntimeError, match="vela imposible"):
        V.descargar(con, cliente, BTC, T0, T0 + timedelta(days=3))
    assert len(guardadas(con)) == 300  # la primera ventana, y nada de la segunda


# --- Resumen ---


def test_resumen_con_los_huecos_de_mas_de_una_hora(con: Conexion) -> None:
    hasta = T0 + timedelta(hours=6)
    # Cierres de 02:00 a 03:00 y de 04:00 a 04:30: faltan el principio, justo una hora, y el final
    minutos = [*range(120, 181, 5), *range(240, 271, 5)]
    V.guardar(con, BTC, {S0 + m * 60 - V.VELA: 1.0 for m in minutos})
    r = V.resumir(con, BTC, T0, hasta)
    assert (r.velas, r.esperadas) == (20, 72)
    assert (r.primera, r.ultima) == (T0 + timedelta(hours=2), T0 + timedelta(hours=4, minutes=30))
    assert r.huecos == [
        (T0, T0 + timedelta(hours=2)),
        (T0 + timedelta(hours=4, minutes=30), hasta),
    ]


def test_resumen_sin_nada_guardado(con: Conexion) -> None:
    hasta = T0 + timedelta(days=1)
    assert V.resumir(con, BTC, T0, hasta) == V.Resumen(0, 288, None, None, [(T0, hasta)])


def test_los_pares_son_unicos_y_con_guion() -> None:
    assert len(set(V.PARES)) == len(V.PARES)
    assert all(p.nombre.count("-") == 1 and p.nombre.isupper() for p in V.PARES)


# --- El programa ---


@pytest.fixture
def programa(
    con_confirmada: Conexion, url_bd: str, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., None]:
    """``scripts/velas.py`` con un par de cada bolsa, dos días de velas y bolsas de mentira."""
    modulo = guion("velas")
    monkeypatch.setattr(config, "variable", lambda _: url_bd)
    monkeypatch.setattr(modulo, "DESDE", datetime.now(UTC) - timedelta(days=2))
    monkeypatch.setattr(V, "PARES", (BTC, V.Par("binance", "USDE-USDT")))

    def lanzar(*opciones: str, precio: float = 1.0, binance: httpx.Response) -> None:
        coinbase = bolsa(lambda _: precio)[0]
        otra = V.Binance(espera=lambda _: None, transport=httpx.MockTransport(lambda _: binance))
        with monkeypatch.context() as m:
            m.setattr(V, "Coinbase", lambda: coinbase)
            m.setattr(V, "Binance", lambda: otra)
            m.setattr("sys.argv", ["velas.py", *opciones])
            modulo.main()

    return lanzar


def test_el_programa_descarga_y_ensena_los_huecos(
    programa: Callable[..., None], con_confirmada: Conexion, capsys: pytest.CaptureFixture[str]
) -> None:
    programa(binance=httpx.Response(200, json=[]))
    assert 570 <= len(guardadas(con_confirmada)) <= 576
    salida = capsys.readouterr().out
    btc, usde = (x for x in salida.splitlines() if "BTC-USD  " in x or "USDE-USDT  " in x)
    assert btc.split()[-1] == "0" and usde.split()[-1] == "1"
    assert "(2 days, " in salida
    salida.encode("cp1252")  # en Windows, la de un archivo si no se activa UTF-8


def test_si_un_par_falla_los_demas_acaban_y_se_avisa(
    programa: Callable[..., None], con_confirmada: Conexion, capsys: pytest.CaptureFixture[str]
) -> None:
    bloqueo = httpx.Response(418, text="bloqueado")
    with pytest.raises(SystemExit, match="1 pares sin terminar: vuelve a lanzarlo y seguirá"):
        programa(binance=bloqueo)
    assert len(guardadas(con_confirmada)) >= 570
    assert "USDE-USDT: HA FALLADO" in capsys.readouterr().err

    with pytest.raises(SystemExit, match="con --repasar, y empezará de nuevo"):
        programa("--repasar", precio=2.0, binance=bloqueo)
    assert set(guardadas(con_confirmada).values()) == {2.0}
