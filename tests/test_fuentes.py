"""Tests de los servicios ya configurados: qué nodo usa cada cosa. Sin red."""

import sys
from typing import Any

import pytest
from ayudas import guion

from vigia import config, fuentes, rpc


def test_el_nodo_con_prisa_se_rinde_antes_y_recuerda_quien_contesta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nodos = ["https://principal", "https://respaldo"]
    pedidos: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(config, "nodos", lambda: nodos)
    monkeypatch.setattr(rpc, "cliente_rpc", lambda n, **opciones: pedidos.append((n, opciones)))
    fuentes.nodo_con_prisa()
    assert pedidos == [(nodos, {"timeout": 10, "reintentos": 2, "recordar": True})]


def test_el_nodo_historico_pide_de_tres_en_tres_y_recuerda_quien_contesta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El de reserva no admite más; y con el principal caído, serían horas de esperas."""
    pedidos: list[tuple[object, dict[str, Any]]] = []
    monkeypatch.setattr(rpc, "cliente_rpc", lambda n, **opciones: pedidos.append((n, opciones)))
    fuentes.nodo_historico()
    assert pedidos == [(config.NODOS_HISTORICOS, {"lote": 3, "recordar": True})]


def test_la_ingesta_lee_con_el_nodo_con_prisa(monkeypatch: pytest.MonkeyPatch) -> None:
    ingesta = guion("ingesta")
    creadas: list[tuple[object, ...]] = []

    class IngestaFalsa:
        def __init__(self, *argumentos: object) -> None:
            creadas.append(argumentos)

        def vuelta(self) -> None:
            pass

    monkeypatch.setattr(ingesta, "Ingesta", IngestaFalsa)
    monkeypatch.setattr(config, "iniciar_log", lambda: None)
    monkeypatch.setattr(config, "variable", lambda _: "postgresql://")
    monkeypatch.setattr(fuentes, "nodos_de_eventos", lambda: None)
    monkeypatch.setattr(sys, "argv", ["ingesta.py", "--una-vez"])
    ingesta.main()
    assert creadas == [("postgresql://", None, fuentes.nodo_con_prisa)]


def test_los_nodos_de_eventos_por_separado() -> None:
    """Cada nombre pregunta a un solo nodo: si no, uno contestaría por el otro."""
    nodos = fuentes.nodos_por_separado()
    assert ["https://" + nombre for nombre in nodos] == list(config.NODOS_DE_EVENTOS)
    assert all(len(n.nodos) == 1 for n in nodos.values())
