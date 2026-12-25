"""Tests de los informes guardados: qué días tocan, cuáles se repiten y qué queda apuntado."""

import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
import test_calidad_hf as th
from ayudas import nodo_falso, siempre, un_dia

from vigia import calidad, progreso
from vigia.bd import Conexion
from vigia.calidad import Control, Dia, informes
from vigia.indexer import bloques

PASA = Control("uno", 7, [], ["ojo"])
FALLA = Control("dos", 5, ["mal", "peor"])
SIN_CONTESTAR = Control("tres", 3, [], sin_mirar=["el nodo no contesta"])

HORA = timedelta(hours=1)


def el(dia: int, hora: int = 0, minuto: int = 0) -> datetime:
    """Un momento de enero de 2027."""
    return datetime(2027, 1, dia, hora, minuto, tzinfo=UTC)


def dias(*numeros: int) -> list[date]:
    return [date(2027, 1, n) for n in numeros]


def con_fotos(con: Conexion, *momentos: datetime) -> None:
    for ts in momentos:
        th.fotografiar_a(con, "aave", 1.5, ts=ts)


def guardar(con: Conexion, fecha: date, *controles: Control, ahora: datetime | None = None) -> None:
    informes.guardar(con, Dia(fecha, 99, 200), controles, ahora or el(9))


# ------------------------------------------------------------------------------------- guardar


@pytest.mark.parametrize(
    ("controles", "esperado"),
    [
        ([PASA, PASA], informes.BIEN),
        ([PASA, FALLA], informes.MAL),
        ([PASA, Control("nada", 0, [])], informes.MAL),
        ([PASA, SIN_CONTESTAR], informes.INCOMPLETO),
        ([FALLA, SIN_CONTESTAR], informes.INCOMPLETO),
        ([Control("las dos", 3, ["mal"], sin_mirar=["no contesta"])], informes.INCOMPLETO),
        ([], informes.INCOMPLETO),
    ],
)
def test_como_acaba_un_informe(controles: Sequence[Control], esperado: str) -> None:
    assert informes.resultado(controles) == esperado


def test_lo_guardado_vuelve_igual(con: Conexion) -> None:
    [uno, dos, tres] = dias(1, 2, 3)
    guardar(con, dos, PASA, FALLA, SIN_CONTESTAR)
    guardar(con, uno, PASA)
    guardar(con, tres, PASA)
    [primero, segundo] = informes.leer(con, uno, dos)
    assert (primero.fecha, primero.resultado, len(primero.controles)) == (uno, informes.BIEN, 1)
    assert (segundo.fecha, segundo.resultado) == (dos, informes.INCOMPLETO)
    assert (segundo.intento, segundo.intentos, segundo.error) == (el(9), 1, None)
    for vuelto, c in zip(segundo.controles, (PASA, FALLA, SIN_CONTESTAR), strict=True):
        assert (vuelto.nombre, vuelto.revisados) == (c.nombre, c.revisados)
        assert (vuelto.fallos, vuelto.avisos) == (list(c.fallos), list(c.avisos))
        assert vuelto.sin_mirar == list(c.sin_mirar)
    bloques_guardados = con.execute("SELECT DISTINCT first_block, last_block FROM quality_reports")
    assert bloques_guardados.fetchall() == [(100, 200)]


def test_repetirlo_quita_el_anterior(con: Conexion) -> None:
    [uno, dos] = dias(1, 2)
    guardar(con, dos, PASA, FALLA)
    guardar(con, uno, SIN_CONTESTAR, FALLA, FALLA)
    informes.apuntar_corte(con, uno, "se cayó", el(9, 1))
    guardar(con, uno, PASA, ahora=el(9, 2))
    [informe, otro] = informes.leer(con, uno, dos)
    assert [c.nombre for c in informe.controles] == ["uno"]
    assert (informe.resultado, informe.error) == (informes.BIEN, None)
    assert (informe.intentos, informe.intento) == (3, el(9, 2))
    assert len(otro.controles) == 2  # el de otro día no se toca


def test_se_guarda_todo_o_nada(con_confirmada: Conexion) -> None:
    [uno] = dias(1)
    guardar(con_confirmada, uno, FALLA)
    imposible = Control("x", 2**70, [])  # no cabe en la columna
    with pytest.raises(psycopg.Error):
        guardar(con_confirmada, uno, PASA, imposible)
    [informe] = informes.leer(con_confirmada, uno, uno)
    assert (informe.resultado, informe.intentos) == (informes.MAL, 1)
    assert [c.nombre for c in informe.controles] == ["dos"]


def test_un_corte_conserva_lo_que_se_sabia(con: Conexion) -> None:
    [uno, dos] = dias(1, 2)
    guardar(con, uno, PASA, SIN_CONTESTAR)
    for fecha in (uno, dos):
        informes.apuntar_corte(con, fecha, "se cayó", el(9, 5))
    [con_controles, sin_nada] = informes.leer(con, uno, dos)
    assert (len(con_controles.controles), con_controles.intentos) == (2, 2)
    assert (len(sin_nada.controles), sin_nada.intentos) == (0, 1)
    for i in (con_controles, sin_nada):
        assert (i.resultado, i.error, i.intento) == (informes.INCOMPLETO, "se cayó", el(9, 5))


# ------------------------------------------------------------------------------- cuáles faltan


@pytest.mark.parametrize(
    ("primera", "esperado"), [(el(3, 0, 3), 3), (el(3, 1), 4), (el(3, 23, 59), 4)]
)
def test_se_empieza_por_el_primer_dia_entero(
    con: Conexion, primera: datetime, esperado: int
) -> None:
    con_fotos(con, primera, el(8))
    assert informes.primer_dia(con) == date(2027, 1, esperado)


def test_sin_fotos_no_toca_nada(con: Conexion) -> None:
    assert informes.primer_dia(con) is None
    assert informes.tocan(con, el(9)) == informes.atrasados(con, el(9)) == []


def test_un_dia_toca_con_la_primera_foto_del_siguiente(con: Conexion) -> None:
    con_fotos(con, el(1), el(2, 23))
    assert informes.tocan(con, el(3, 0, 10)) == dias(1)
    con_fotos(con, el(3))
    assert informes.tocan(con, el(3, 0, 20)) == dias(1, 2)


def test_mientras_se_recuperan_fotos_no_toca_ninguno(con: Conexion) -> None:
    con_fotos(con, el(1), el(3, 10))
    assert informes.tocan(con, el(3, 11, 59)) == dias(1, 2)
    assert informes.tocan(con, el(3, 12)) == []


def test_solo_se_repiten_los_incompletos(con: Conexion) -> None:
    con_fotos(con, el(1), el(9))
    for fecha, control in zip(dias(1, 2, 3), (PASA, FALLA, SIN_CONTESTAR), strict=True):
        guardar(con, fecha, control, ahora=el(5))
    assert informes.tocan(con, el(9)) == dias(3, 4, 5, 6, 7, 8)


@pytest.mark.parametrize(
    ("intentos", "horas"), [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (6, 24), (9, 24)]
)
def test_cada_vez_se_espera_mas(con: Conexion, intentos: int, horas: int) -> None:
    con_fotos(con, el(1), el(3, 3))
    [uno, dos] = dias(1, 2)
    guardar(con, dos, PASA)
    informes.apuntar_corte(con, uno, "se cayó", el(3, 4) - horas * HORA)
    con.execute("UPDATE quality_reports SET attempts = %s", (intentos,))
    assert informes.tocan(con, el(3, 4)) == [uno]
    assert informes.tocan(con, el(3, 4) - timedelta(seconds=1)) == []


def test_los_reintentos_tienen_un_tope(con: Conexion) -> None:
    """Y el día se sigue echando de menos, hasta que se repita a mano."""
    con_fotos(con, el(1), el(2))
    [uno] = dias(1)
    for _ in range(informes.MAXIMO_INTENTOS):
        informes.apuntar_corte(con, uno, "se cayó", el(1))
    con_fotos(con, el(20))
    assert uno not in informes.tocan(con, el(20))
    assert uno in informes.atrasados(con, el(20))


def test_se_echan_de_menos_al_dia_de_acabar(con: Conexion) -> None:
    """También los que no se pueden hacer porque la ingesta no avanza."""
    con_fotos(con, el(1), el(3, 5))
    assert informes.atrasados(con, el(2, 23, 59)) == []
    assert informes.atrasados(con, el(3)) == dias(1)
    [uno, dos] = dias(1, 2)
    guardar(con, uno, FALLA)
    informes.apuntar_corte(con, dos, "se cayó", el(3))
    assert informes.atrasados(con, el(5, 12)) == dias(2, 3)
    guardar(con, dos, SIN_CONTESTAR)
    assert informes.atrasados(con, el(5, 12)) == dias(2, 3)


# ----------------------------------------------------------------------------------- el servicio


def hacer_siguiente(
    con: Conexion, ahora: datetime, salida: Sequence[Control] | Exception
) -> tuple[bool, list[date]]:
    """(Lo que devuelve ``siguiente``, qué días ha revisado)."""
    vistos: list[date] = []

    def revisar(fecha: date) -> tuple[Dia, list[Control]]:
        vistos.append(fecha)
        if isinstance(salida, Exception):
            raise salida
        return Dia(fecha, 1, 2), list(salida)

    return informes.siguiente(con, revisar, lambda: ahora), vistos


def test_se_ponen_al_dia_por_orden(con: Conexion) -> None:
    con_fotos(con, el(1), el(4))
    assert hacer_siguiente(con, el(4, 1), [PASA]) == (True, dias(1))
    assert hacer_siguiente(con, el(4, 1), [FALLA]) == (True, dias(2))
    assert hacer_siguiente(con, el(4, 1), [SIN_CONTESTAR]) == (False, dias(3))
    assert hacer_siguiente(con, el(4, 1, 59), [PASA]) == (False, [])
    guardados = informes.leer(con, *dias(1, 9))
    assert [i.resultado for i in guardados] == [informes.BIEN, informes.MAL, informes.INCOMPLETO]
    assert [i.intento for i in guardados] == [el(4, 1)] * 3
    # A la hora, solo el incompleto
    con_fotos(con, el(4, 1))
    assert hacer_siguiente(con, el(4, 2), [PASA]) == (False, dias(3))
    assert informes.leer(con, *dias(3, 3))[0].resultado == informes.BIEN


def test_un_dia_que_se_corta_no_frena_a_los_demas(
    con: Conexion, caplog: pytest.LogCaptureFixture
) -> None:
    con_fotos(con, el(1), el(3))
    assert hacer_siguiente(con, el(3, 1), RuntimeError("Ningún nodo respondió")) == (False, dias(1))
    [aviso] = caplog.records
    assert (aviso.levelno, bool(aviso.exc_info)) == (logging.WARNING, False)
    assert hacer_siguiente(con, el(3, 1), [PASA]) == (False, dias(2))
    [cortado, hecho] = informes.leer(con, *dias(1, 2))
    assert (cortado.resultado, cortado.error) == (informes.INCOMPLETO, "Ningún nodo respondió")
    assert hecho.resultado == informes.BIEN


def test_si_no_se_puede_guardar_tambien_se_espera(con: Conexion) -> None:
    """Si no, ese día se repetiría entero cada diez minutos, por delante de los demás."""
    con_fotos(con, el(1), el(3))
    assert hacer_siguiente(con, el(3, 1), [Control("x", 2**70, [])]) == (False, dias(1))
    assert hacer_siguiente(con, el(3, 1), [PASA]) == (False, dias(2))
    [cortado, _] = informes.leer(con, *dias(1, 2))
    assert (cortado.intentos, cortado.controles) == (1, [])
    assert cortado.error == "NumericValueOutOfRange"


def test_de_un_error_inesperado_solo_se_guarda_el_tipo(
    con: Conexion, caplog: pytest.LogCaptureFixture
) -> None:
    """Su texto podría llevar la dirección de un nodo, con la clave."""
    con_fotos(con, el(1), el(2))
    hacer_siguiente(con, el(2, 1), KeyError("https://nodo/v2/clave"))
    [informe] = informes.leer(con, *dias(1, 1))
    assert informe.error == "KeyError"
    [aviso] = caplog.records
    assert "clave" not in aviso.getMessage()
    assert aviso.exc_info


def test_lo_que_no_pasa_queda_en_el_log(con: Conexion, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    con_fotos(con, el(1), el(2))
    hacer_siguiente(con, el(2, 1), [PASA, FALLA, SIN_CONTESTAR, Control("cuatro", 0, [])])
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("INFO", "Informe del 2027-01-01: pasan 1 de 4, 1 avisos"),
        ("ERROR", "2027-01-01, dos: 2 fallos, como: mal"),
        ("WARNING", "2027-01-01, tres: sin mirar. el nodo no contesta"),
        ("ERROR", "2027-01-01, cuatro: no había nada que mirar"),
    ]


# -------------------------------------------------------------------------------------- hacerlo


def test_solo_se_revisa_un_dia_completo(con: Conexion, monkeypatch: pytest.MonkeyPatch) -> None:
    """Con todos sus eventos y todas sus fotos: si no, saldrían fallos que no lo son."""
    revisado = un_dia(3, 8)
    topes: list[int] = []

    def dia(_leer: bloques.LectorMarcas, fecha: date, tope: int) -> Dia:
        topes.append(tope)
        assert fecha == revisado.fecha
        return revisado

    monkeypatch.setattr(calidad, "dia", dia)
    monkeypatch.setattr(calidad, "revisar", lambda *_: [PASA])

    def hacer() -> tuple[Dia, list[Control]]:
        return informes.hacer(con, nodo_falso(siempre("0x")), {}, revisado.fecha)

    progreso.anotar(con, progreso.eventos("morpho"), 9)
    with pytest.raises(informes.TodaviaNo, match="no hay eventos"):
        hacer()
    progreso.anotar(con, progreso.eventos("aave"), 10)
    con_fotos(con, revisado.fin - HORA)
    with pytest.raises(informes.TodaviaNo, match="fotos"):
        hacer()
    con_fotos(con, revisado.fin)
    assert hacer() == (revisado, [PASA])
    assert set(topes) == {9}  # hasta donde llegan los dos protocolos


@pytest.mark.parametrize(("donde", "tipo"), [("dia", informes.TodaviaNo), ("revisar", ValueError)])
def test_un_dato_malo_no_es_un_dia_sin_terminar(
    con: Conexion, monkeypatch: pytest.MonkeyPatch, donde: str, tipo: type[Exception]
) -> None:
    def falla(*_: object) -> None:
        raise ValueError("anterior")

    monkeypatch.setattr(calidad, "dia", lambda *_: un_dia(3, 8))
    monkeypatch.setattr(calidad, donde, falla)
    for protocolo in ("morpho", "aave"):
        progreso.anotar(con, progreso.eventos(protocolo), 9)
    with pytest.raises(ValueError, match="anterior") as error:
        informes.hacer(con, nodo_falso(siempre("0x")), {}, un_dia(3, 8).fecha)
    assert error.type is tipo
