"""Tests de los servicios ya configurados: qué nodo usa cada cosa. Sin red."""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from vigia import config, fuentes, rpc

GUION = Path(__file__).parent.parent / "scripts" / "ingesta.py"


def test_el_nodo_con_prisa_se_rinde_antes_y_recuerda_quien_contesta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nodos = ["https://principal", "https://respaldo"]
    pedidos: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(config, "nodos", lambda: nodos)
    monkeypatch.setattr(rpc, "cliente_rpc", lambda n, **opciones: pedidos.append((n, opciones)))
    fuentes.nodo_con_prisa()
    assert pedidos == [(nodos, {"timeout": 10, "reintentos": 2, "recordar": True})]


def test_la_ingesta_hace_las_fotos_con_el_nodo_con_prisa(monkeypatch: pytest.MonkeyPatch) -> None:
    especificacion = importlib.util.spec_from_file_location("guion_ingesta", GUION)
    assert especificacion and especificacion.loader
    guion = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(guion)
    creadas: list[dict[str, object]] = []

    class IngestaFalsa:
        def __init__(self, *_: object, **opciones: object) -> None:
            creadas.append(opciones)

        def vuelta(self) -> None:
            pass

    monkeypatch.setattr(guion, "Ingesta", IngestaFalsa)
    monkeypatch.setattr(config, "iniciar_log", lambda: None)
    monkeypatch.setattr(config, "variable", lambda _: "postgresql://")
    monkeypatch.setattr(fuentes, "nodo", lambda: None)
    monkeypatch.setattr(fuentes, "nodos_de_eventos", lambda: None)
    monkeypatch.setattr(sys, "argv", ["ingesta.py", "--una-vez"])
    guion.main()
    assert creadas == [{"nodo_foto": fuentes.nodo_con_prisa}]
