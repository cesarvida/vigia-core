"""Tipos de cambio de la cadena: a qué bloque corresponde cada hora, qué se lee y cómo se sigue."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import test_aave_posiciones as de_aave
from ayudas import guion, lecturas_de, palabra, respuesta_multicall

from vigia import config, fuentes, series
from vigia import tasas as T
from vigia.bd import Conexion
from vigia.rpc import Llamada, LlamarLote, Respuesta

HORA = 1800
"""Bloques, a 2 segundos cada uno."""
PRIMERO = HORA - (de_aave.INICIO % 3600) // 2
"""El bloque de la primera hora en punto. Aquí los bloques se cuentan desde él."""
T0 = datetime.fromtimestamp(de_aave.INICIO + 2 * PRIMERO, UTC)
MEDIA = 900
WSTETH = T.Tasa("wstETH-ETH", "0x" + "a1" * 20)
BOVEDA = T.Tasa("wsuperOETHb-ETH", "0x" + "b2" * 20, lectura="convertToAssets")


def eventos(con: Conexion, *bloques: int) -> None:
    for b in bloques:
        de_aave.indices(con, PRIMERO + b, 1, 1)


def ronda(valor: int) -> str:
    """Lo que responde ``latestRoundData``: ronda, valor, dos horas y otra vez la ronda."""
    return "0x" + "".join(palabra(x) for x in (7, valor, 1, 1, 7))


def nodo(valor: Callable[[int, str], str | None], leidos: list[int] | None = None) -> LlamarLote:
    """Un nodo con historia: ``valor`` recibe el bloque y el contrato."""

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        respuestas: list[Respuesta] = []
        for _, (llamada, bloque) in llamadas:
            b = int(bloque, 16) - PRIMERO
            if leidos is not None:
                leidos.append(b)
            crudas = [valor(b, contrato) for contrato, _ in lecturas_de(llamada["data"])]
            respuestas.append({"result": respuesta_multicall(crudas)})
        return respuestas

    return llamar


def bloques(con: Conexion, desde: int, hasta: int) -> list[tuple[int, int]]:
    """(hora, bloque) de cada hora, contadas desde ``T0``."""
    horas = T.bloques_por_hora(con, T0 + desde * T.HORA, T0 + hasta * T.HORA)
    return [((h - T0) // T.HORA, b - PRIMERO) for h, b in horas]


def guardadas(con: Conexion, tasa: T.Tasa) -> dict[int, float]:
    """Horas desde ``T0`` → valor."""
    tabla = series.leer(con, tasa.serie, T0 - T.HORA, T0 + timedelta(days=99))
    return {int((ts - T0) / T.HORA): v for ts, v in tabla.rows()}


# --- El bloque de cada hora ---


def test_el_bloque_de_cada_hora_es_el_ultimo_de_antes(con: Conexion) -> None:
    """El que sale justo a la hora en punto ya es de después."""
    eventos(con, 5, HORA - 1, HORA, HORA + 7, 2 * HORA, 2 * HORA + 1)
    assert bloques(con, 1, 2) == [(1, HORA - 1), (2, HORA + 7)]


def test_con_la_cadena_vacia_un_rato_vale_el_bloque_anterior(con: Conexion) -> None:
    """El 25-jun-2026, Base estuvo 75 minutos sin transacciones: nada pudo cambiar."""
    eventos(con, HORA + MEDIA, 3 * HORA + 1)
    assert bloques(con, 2, 3) == [(2, HORA + MEDIA), (3, HORA + MEDIA)]


def test_si_faltan_eventos_no_se_inventa_el_bloque(con: Conexion) -> None:
    eventos(con, 1, HORA + 1, 5 * HORA)
    assert bloques(con, 1, 3) == [(1, 1)]  # la ingesta parece ir por ahí
    with pytest.raises(ValueError, match="No hay eventos antes de"):
        bloques(con, 1, 5)
    with pytest.raises(ValueError, match="No hay eventos antes de"):
        bloques(con, 5, 5)


def test_sin_eventos_de_aave_lo_dice(con: Conexion) -> None:
    with pytest.raises(ValueError, match="cárgalos antes"):
        bloques(con, 1, 5)


def test_se_para_en_la_ultima_hora_terminada(con: Conexion) -> None:
    eventos(con, 1, HORA + 1, 2 * HORA + 1)
    assert bloques(con, 1, 9) == [(1, 1), (2, HORA + 1)]
    assert bloques(con, 1, 0) == []


# --- Qué se lee ---


def test_cada_contrato_se_lee_a_su_manera() -> None:
    lbtc = T.Tasa("LBTC-BTC", "0x" + "c3" * 20, 8)
    usde = T.Tasa("USDe-USDC", "0x" + "d4" * 20, 24, "price")
    dicen = {
        WSTETH.contrato: ronda(1_250_000_000_000_000_000),
        BOVEDA.contrato: "0x" + palabra(1_100_000_000_000_000_000),
        lbtc.contrato: ronda(100_500_000),
        usde.contrato: "0x" + palabra(10**24),
    }
    pedidas: list[tuple[str, str]] = []

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        [(_, (llamada, bloque))] = llamadas
        assert bloque == hex(99)
        pedidas.extend(lecturas_de(llamada["data"]))
        return [{"result": respuesta_multicall([dicen[c] for c, _ in pedidas])}]

    assert T.leer(llamar, [WSTETH, BOVEDA, lbtc, usde], [99]) == [[1.25, 1.1, 1.005, 1.0]]
    # A la bóveda se le pregunta por una unidad entera
    assert int(pedidas[1][1][-64:], 16) == 10**18
    assert [len(d) for _, d in pedidas] == [10, 74, 10, 10]


@pytest.mark.parametrize(
    "crudo", [None, "0x", "0x" + palabra(7), ronda(5)[:80], ronda(0), ronda(2**256 - 5)]
)
def test_sin_un_valor_con_sentido_no_hay_tasa(crudo: str | None) -> None:
    """El contrato no existe aún, falla, responde a medias, da cero o un número negativo."""
    assert T.leer(nodo(lambda *_: crudo), [WSTETH], [1]) == [[None]]


@pytest.mark.parametrize("respuesta", [{"error": {"code": -32603}}, {"result": "0x"}, {}])
def test_si_el_nodo_no_tiene_el_bloque_se_para(respuesta: Respuesta) -> None:
    with pytest.raises(RuntimeError, match="no puede leer el bloque 5"):
        T.leer(lambda _: [respuesta], [WSTETH], [5])


# --- Descargar y seguir ---


def cada_hora(con: Conexion, n: int) -> None:
    """Un evento un poco antes de cada hora, y otro después de la última."""
    eventos(con, *[h * HORA - 10 for h in range(1, n + 1)], n * HORA + 5)


def valor_por_bloque(b: int, _: str) -> str:
    return ronda(10**18 + b)


def test_se_guarda_cada_hora_con_su_valor(con: Conexion, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(T, "POR_VENTANA", 4)
    cada_hora(con, 10)
    leidos: list[int] = []
    bien = nodo(valor_por_bloque, leidos)
    n = T.descargar(con, bien, [WSTETH], T0 + T.HORA, T0 + timedelta(hours=10, minutes=59))
    assert n == 10
    esperado = {h: (10**18 + h * HORA - 10) / 10**18 for h in range(1, 11)}
    assert guardadas(con, WSTETH) == esperado
    assert leidos == [h * HORA - 10 for h in range(1, 11)]


def test_tras_un_corte_sigue_y_lo_nuevo_empieza_desde_el_principio(
    con: Conexion, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(T, "POR_VENTANA", 4)
    cada_hora(con, 12)
    ahora = T0 + 12 * T.HORA

    def se_cae(b: int, _: str) -> str:
        if b > 9 * HORA:
            raise RuntimeError("sin nodo")
        return ronda(10**18)

    with pytest.raises(RuntimeError, match="sin nodo"):
        T.descargar(con, nodo(se_cae), [WSTETH], T0 + T.HORA, ahora)
    assert list(guardadas(con, WSTETH)) == list(range(1, 9))  # las dos ventanas enteras

    leidos: list[int] = []
    bien = nodo(lambda *_: ronda(10**18), leidos)
    assert T.descargar(con, bien, [WSTETH], T0 + T.HORA, ahora) == 4
    assert leidos[0] == 5 * HORA - 10  # repasa 3 horas

    leidos.clear()
    assert T.descargar(con, bien, [WSTETH, BOVEDA], T0 + T.HORA, ahora) > 0
    assert leidos[0] == HORA - 10  # la bóveda es nueva
    assert len(guardadas(con, WSTETH)) == 12


def test_al_seguir_no_se_toca_lo_antiguo_y_con_repasar_si(con: Conexion) -> None:
    cada_hora(con, 9)
    ahora = T0 + 9 * T.HORA
    T.descargar(con, nodo(lambda *_: ronda(10**18)), [WSTETH], T0 + T.HORA, ahora)
    doble = nodo(lambda *_: ronda(2 * 10**18))
    assert T.descargar(con, doble, [WSTETH], T0 + T.HORA, ahora) == 4  # de la 6 a la 9
    assert T.descargar(con, doble, [WSTETH], T0 + T.HORA, ahora, repasar=True) == 5
    assert set(guardadas(con, WSTETH).values()) == {2.0}


def test_una_tasa_sin_estrenar_no_obliga_a_empezar_de_nuevo(
    con: Conexion, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mGLO no existe hasta junio de 2026: hasta entonces, no tiene nada guardado."""
    monkeypatch.setattr(T, "POR_VENTANA", 4)
    cada_hora(con, 12)
    futura = T.Tasa("mGLO-USD", "0x" + "f6" * 20, desde=T0 + 11 * T.HORA)

    def leer_hasta(hora: int) -> list[int]:
        leidos: list[int] = []
        bien = nodo(lambda *_: ronda(10**18), leidos)
        T.descargar(con, bien, [WSTETH, futura], T0 + T.HORA, T0 + hora * T.HORA)
        return leidos

    leer_hasta(8)
    assert leer_hasta(12)[0] == 5 * HORA - 10  # las 3 horas de repaso de la otra
    assert list(guardadas(con, futura)) == [11, 12]


def test_al_repasar_se_borra_lo_que_ya_no_vale(con: Conexion) -> None:
    """Se descubre que los primeros valores eran malos, o el contrato ya no da alguno."""
    cada_hora(con, 6)
    ahora = T0 + 6 * T.HORA
    bien = nodo(lambda *_: ronda(10**18))
    T.descargar(con, bien, [WSTETH, BOVEDA], T0 + T.HORA, ahora)
    corregida = replace(WSTETH, desde=T0 + 3 * T.HORA)
    a_medias = nodo(lambda b, _: None if 4 * HORA < b < 5 * HORA else ronda(10**18))
    n = T.descargar(con, a_medias, [corregida], T0 + T.HORA, ahora, repasar=True)
    assert n == 3
    assert list(guardadas(con, WSTETH)) == [3, 4, 6]
    assert len(guardadas(con, BOVEDA)) == 6


def test_avisa_de_por_donde_va(con: Conexion, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(T, "POR_VENTANA", 4)
    cada_hora(con, 6)
    avisos: list[datetime] = []
    bien = nodo(lambda *_: ronda(10**18))
    T.descargar(con, bien, [WSTETH], T0 + T.HORA, T0 + 6 * T.HORA, avisar=avisos.append)
    assert avisos == [T0 + 4 * T.HORA, T0 + 6 * T.HORA]


def test_antes_de_su_fecha_no_se_guarda(con: Conexion) -> None:
    """syrupUSDC-USDC dio un valor 10 veces menor sus primeros días."""
    cada_hora(con, 6)
    tarde = T.Tasa("syrupUSDC-USDC", "0x" + "e5" * 20, desde=T0 + 4 * T.HORA)
    leidos: list[int] = []
    bien = nodo(lambda *_: ronda(10**18), leidos)
    T.descargar(con, bien, [tarde], T0 + T.HORA, T0 + 6 * T.HORA)
    assert list(guardadas(con, tarde)) == [4, 5, 6]
    assert min(leidos) == 4 * HORA - 10  # ni se lee, si no hace falta para otra
    T.descargar(con, bien, [WSTETH, tarde], T0 + T.HORA, T0 + 6 * T.HORA)
    assert list(guardadas(con, tarde)) == [4, 5, 6]
    assert list(guardadas(con, WSTETH)) == [1, 2, 3, 4, 5, 6]


# --- La lista y el programa ---


def test_las_tasas_no_se_repiten_y_estan_bien_escritas() -> None:
    assert len({t.nombre for t in T.TASAS}) == len({t.contrato for t in T.TASAS}) == len(T.TASAS)
    for t in T.TASAS:
        assert t.contrato == t.contrato.lower() and len(bytes.fromhex(t.contrato[2:])) == 20
        assert t.lectura in T.LECTURAS and t.nombre.rsplit("-", 1)[1] in {
            "ETH",
            "BTC",
            "USD",
            "USDC",
        }


def test_el_programa_lee_y_ensena_lo_que_hay(
    con_confirmada: Conexion,
    url_bd: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    modulo = guion("tasas")
    cada_hora(con_confirmada, 5)

    class Reloj(datetime):
        @classmethod
        def now(cls, tz: object = None) -> "Reloj":
            t = T0 + timedelta(hours=5, minutes=30)
            return cls(t.year, t.month, t.day, t.hour, t.minute, tzinfo=UTC)

    monkeypatch.setattr(modulo, "datetime", Reloj)
    monkeypatch.setattr(modulo, "DESDE", T0 + T.HORA)
    monkeypatch.setattr(config, "variable", lambda _: url_bd)
    dicen = nodo(lambda *_: ronda(10**18))
    monkeypatch.setattr(fuentes, "nodo_historico", lambda: dicen)
    monkeypatch.setattr("sys.argv", ["tasas.py"])
    modulo.main()
    salida = capsys.readouterr().out
    assert "wstETH-ETH" in salida and "PT-USR-24APR2025" in salida
    assert list(guardadas(con_confirmada, T.TASAS[0])) == [1, 2, 3, 4, 5]
    salida.encode("cp1252")
