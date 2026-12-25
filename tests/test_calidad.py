"""Tests de los controles de calidad: qué es un día, qué es aprobar y cuáles se hacen."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from types import ModuleType

import pytest
import test_calidad_hf as th
from ayudas import nodo_falso, siempre, un_dia

from vigia import calidad
from vigia.bd import Conexion
from vigia.calidad import Control, conciliacion, eventos, fotos, hf, oraculos


def reloj(bloques: Sequence[int]) -> dict[int, int]:
    """Un bloque cada 7 segundos: ninguno cae justo en medianoche."""
    return {b: 1_700_000_000 + 7 * b for b in bloques}


def test_los_dias_no_se_pisan_ni_dejan_huecos() -> None:
    fechas = [date(2023, 11, d) for d in (20, 21, 22)]
    dias = [calidad.dia(reloj, f, 100_000) for f in fechas]
    for d in dias:
        [primero, ultimo] = [
            datetime.fromtimestamp(reloj([b])[b], UTC).date() for b in (d.antes + 1, d.ultimo)
        ]
        assert primero == ultimo == d.fecha
    assert [d.antes for d in dias[1:]] == [d.ultimo for d in dias[:-1]]


def test_un_dia_sin_terminar_no_se_revisa() -> None:
    ultimo = calidad.dia(reloj, date(2023, 11, 20), 100_000).ultimo
    with pytest.raises(ValueError, match="anterior"):
        calidad.dia(reloj, date(2023, 11, 20), ultimo)
    assert calidad.dia(reloj, date(2023, 11, 20), ultimo + 1).ultimo == ultimo


def test_no_mirar_nada_no_es_aprobar() -> None:
    assert not Control("x", 0, []).bien
    assert Control("x", 1, []).bien
    assert not Control("x", 1, ["mal"]).bien
    assert not Control("x", 1, [], sin_mirar=["no contesta"]).bien
    assert Control("x", 1, [], avisos=["parado"]).bien


@pytest.mark.parametrize(("primera", "controles"), [(24, 15), (25, 8)])
def test_revisar_lo_mira_todo(
    con: Conexion, monkeypatch: pytest.MonkeyPatch, primera: int, controles: int
) -> None:
    """Los de las fotos, desde el día de la primera."""
    th.fotografiar_a(con, "aave", 1.5, ts=th.A_LAS_00.replace(day=primera))
    monkeypatch.setattr(eventos, "filtro_de_todos", lambda _: {})
    sueltos: list[tuple[ModuleType, str]] = [
        (eventos, "en_otros_nodos"),
        (eventos, "horas"),
        (oraculos, "parados"),
        (fotos, "huecos"),
        (fotos, "imposibles"),
        (fotos, "coherentes"),
    ]
    varios: list[tuple[ModuleType, str, int]] = [
        (conciliacion, "conciliar", 5),
        (fotos, "deuda", 2),
        (hf, "contra_los_contratos", 2),
    ]
    for modulo, funcion in sueltos:
        monkeypatch.setattr(modulo, funcion, lambda *_, f=funcion: Control(f, 1, []))
    for modulo, funcion, n in varios:
        monkeypatch.setattr(modulo, funcion, lambda *_, f=funcion, n=n: [Control(f, 1, [])] * n)
    nombres = [c.nombre for c in calidad.revisar(con, nodo_falso(siempre("0x")), {}, un_dia(0, 1))]
    assert len(nombres) == controles
    de_fotos = {"huecos", "imposibles", "coherentes", "deuda", "contra_los_contratos"}
    assert de_fotos & set(nombres) == (de_fotos if primera == 24 else set())
