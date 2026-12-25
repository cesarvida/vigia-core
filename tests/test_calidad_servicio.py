"""Tests del servicio de los informes: cuándo sigue, cuándo espera y cómo termina. Sin red ni base
de datos."""

import sys
from collections.abc import Callable, Sequence
from contextlib import nullcontext

import pytest
from ayudas import guion

from vigia import bd, config, fuentes
from vigia.calidad import informes


class Fin(Exception):
    """Corta el servicio, que no termina nunca."""


def arrancar(
    monkeypatch: pytest.MonkeyPatch,
    pasos: Sequence[bool | Exception],
    *opciones: str,
    tocan: Callable[..., object] | None = None,
) -> list[float]:
    """Arranca el servicio. Cada paso es lo que dice ``siguiente``: si queda algo por hacer, o un
    fallo. Devuelve los segundos que ha esperado cada vez; al acabarse los pasos, se corta."""
    calidad = guion("calidad")
    esperas: list[float] = []
    pendientes = list(pasos)

    def siguiente(*_: object) -> bool:
        paso = pendientes.pop(0)
        if isinstance(paso, Exception):
            raise paso
        return paso

    def esperar(segundos: float) -> None:
        esperas.append(segundos)
        if not pendientes:
            raise Fin

    monkeypatch.setattr(config, "iniciar_log", lambda: None)
    monkeypatch.setattr(config, "variable", lambda _: "postgresql://")
    monkeypatch.setattr(fuentes, "nodo", lambda: None)
    monkeypatch.setattr(fuentes, "nodos_por_separado", dict)
    monkeypatch.setattr(bd, "conectar", lambda _: nullcontext())
    monkeypatch.setattr(informes, "siguiente", siguiente)
    monkeypatch.setattr(informes, "tocan", tocan or (lambda *_: pendientes))
    monkeypatch.setattr(calidad.time, "sleep", esperar)
    monkeypatch.setattr(sys, "argv", ["calidad.py", *opciones])
    if "--una-vez" in opciones:
        calidad.main()
        assert not pendientes
    else:
        with pytest.raises(Fin):
            calidad.main()
    return esperas


def test_hace_seguidos_los_que_tocan_y_despues_espera(monkeypatch: pytest.MonkeyPatch) -> None:
    assert arrancar(monkeypatch, [True, True, False, False]) == [600, 600]


def test_cada_fallo_seguido_dobla_la_espera_hasta_un_dia(monkeypatch: pytest.MonkeyPatch) -> None:
    caida = OSError("sin base de datos")
    esperas = arrancar(monkeypatch, [*[caida] * 10, False, caida], "--cada", "300")
    assert esperas[:9] == [300 * 2**n for n in range(9)]
    assert esperas[9:] == [86_400, 300, 300]  # al volver a funcionar, empieza de nuevo


def test_una_vez_hace_los_que_tocan_y_termina(monkeypatch: pytest.MonkeyPatch) -> None:
    """También si uno se corta, que es cuando ``siguiente`` dice que no queda nada."""
    assert arrancar(monkeypatch, [True, False, False], "--una-vez") == []


def test_una_vez_sale_con_error_si_no_ha_podido(monkeypatch: pytest.MonkeyPatch) -> None:
    casos: list[list[bool | Exception]] = [[OSError("sin base")], [True, OSError("a mitad")]]
    for pasos in casos:
        with pytest.raises(SystemExit) as salida:
            arrancar(monkeypatch, pasos, "--una-vez")
        assert salida.value.code == 1


def test_una_vez_no_olvida_un_fallo_al_mirar_lo_que_falta(monkeypatch: pytest.MonkeyPatch) -> None:
    """Aunque a la siguiente fuera a ir bien."""
    respuestas: list[list[object] | None] = [None, []]

    def tocan(*_: object) -> list[object]:
        if (respuesta := respuestas.pop(0)) is None:
            raise OSError("sin base de datos")
        return respuesta

    with pytest.raises(SystemExit) as salida:
        arrancar(monkeypatch, [True, False], "--una-vez", tocan=tocan)
    assert salida.value.code == 1
