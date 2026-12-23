"""Tests de los eventos pedidos con eth_getLogs, con nodos inventados."""

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vigia.indexer import getlogs, masiva
from vigia.rpc import Llamada, Respuesta

FILTRO: masiva.Filtro = {
    ("0xaa",): ["0x01"],
    tuple(f"0x{n:02x}" for n in range(15)): ["0x02", "0x03"],
}


def un_log(bloque: int, posicion: int, temas: int = 1, hora: bool = True) -> dict[str, Any]:
    log: dict[str, Any] = {
        "blockNumber": hex(bloque),
        "logIndex": hex(posicion),
        "transactionHash": "0x" + "11" * 32,
        "address": "0x" + "bb" * 20,
        "topics": ["0x" + f"{i + 1:02x}" * 32 for i in range(temas)],
        "data": "0x",
    }
    if hora:
        log["blockTimestamp"] = hex(1_700_000_000 + bloque)
    return log


class NodoFalso:
    """Contesta a cada llamada con lo que diga ``responder`` y apunta lo que le piden."""

    def __init__(self, responder: Callable[[Llamada], Respuesta]) -> None:
        self.responder = responder
        self.pedidas: list[Llamada] = []

    def __call__(self, llamadas: Sequence[Llamada]) -> list[Respuesta]:
        self.pedidas += llamadas
        return [self.responder(x) for x in llamadas]


def sin_eventos(_: Llamada) -> Respuesta:
    return {"result": []}


def caido(_: Sequence[Llamada]) -> list[Respuesta]:
    raise RuntimeError("no contesta")


def test_reparte_los_contratos_de_10_en_10() -> None:
    nodo = NodoFalso(sin_eventos)
    getlogs.NodosDeEventos([nodo]).eventos(FILTRO, 100, 199)
    filtros = [parametros[0] for _, parametros in nodo.pedidas]
    assert [len(f["address"]) for f in filtros] == [1, 10, 5]
    assert [c for f in filtros for c in f["address"]] == [c for grupo in FILTRO for c in grupo]
    assert [f["topics"] for f in filtros] == [[["0x01"]], [["0x02", "0x03"]], [["0x02", "0x03"]]]
    assert {(f["fromBlock"], f["toBlock"]) for f in filtros} == {("0x64", "0xc7")}


def test_un_grupo_sin_contratos_no_se_pide() -> None:
    """Para el nodo, una lista de contratos vacía son todos los de la cadena."""
    nodo = NodoFalso(sin_eventos)
    nodos = getlogs.NodosDeEventos([nodo])
    nodos.eventos({("0xaa",): ["0x01"], (): ["0x02"]}, 1, 2)
    assert [parametros[0]["address"] for _, parametros in nodo.pedidas] == [["0xaa"]]
    with pytest.raises(RuntimeError, match="contratos"):
        nodos.eventos({(): ["0x02"]}, 1, 2)


def test_da_la_misma_tabla_que_la_descarga_masiva() -> None:
    tabla = getlogs.normalizar([un_log(7, 1, temas=4), un_log(5, 2), un_log(5, 0)])
    assert tabla.schema == masiva.ESQUEMA
    assert tabla["bloque"].to_pylist() == [5, 5, 7]
    assert tabla["log_index"].to_pylist() == [0, 2, 1]
    assert tabla["ts"].to_pylist() == [1_700_000_005, 1_700_000_005, 1_700_000_007]
    assert tabla["topic1"].to_pylist() == [None, None, b"\x02" * 32]
    assert tabla["data"].to_pylist() == [b""] * 3
    assert getlogs.normalizar([]).schema == masiva.ESQUEMA


def test_sin_la_hora_del_bloque_da_error() -> None:
    with pytest.raises(RuntimeError, match="hora del bloque 5"):
        getlogs.normalizar([un_log(5, 0, hora=False)])


def test_si_el_primer_nodo_falla_pregunta_al_de_reserva() -> None:
    reserva = NodoFalso(lambda _: {"result": "0x10"})
    assert getlogs.NodosDeEventos([caido, reserva]).ultimo_bloque() == 16


def test_si_fallan_todos_da_error_con_lo_que_dijo_cada_uno() -> None:
    atrasado = NodoFalso(
        lambda _: {"error": {"message": "block range extends beyond current head block"}}
    )
    with pytest.raises(RuntimeError, match=r"no contesta; block range extends beyond"):
        getlogs.NodosDeEventos([caido, atrasado]).eventos(FILTRO, 1, 9)


@pytest.mark.parametrize(
    "resultado",
    [None, [un_log(1, 0, hora=False)], [{"blockTimestamp": "0x1"}]],
)
def test_si_un_nodo_manda_algo_que_no_vale_se_pregunta_al_siguiente(resultado: Any) -> None:
    malo = NodoFalso(lambda _: {"result": resultado})
    bueno = NodoFalso(lambda _: {"result": [un_log(1, 0)]})
    tabla = getlogs.NodosDeEventos([malo, bueno]).eventos({("0xaa",): ["0x01"]}, 1, 1)
    assert tabla.num_rows == 1
    assert bueno.pedidas


def test_un_nodo_atrasado_no_vale() -> None:
    atrasado = NodoFalso(lambda _: {"result": "0x10"})
    al_dia = NodoFalso(lambda _: {"result": "0x20"})
    nodos = getlogs.NodosDeEventos([atrasado, al_dia])
    assert nodos.ultimo_bloque(minimo=16) == 16
    assert nodos.ultimo_bloque(minimo=17) == 32
    with pytest.raises(RuntimeError, match="atrasado"):
        nodos.ultimo_bloque(minimo=33)


@pytest.mark.parametrize(
    "error",
    [  # los mensajes reales de PublicNode y de Tenderly, el 23-dic-2026
        {"message": "query exceeds max results 20000, retry with the range 1-2"},
        {"message": "invalid params", "data": "Query returned more than 20000 results."},
        {"message": "invalid params", "data": "Block range too large: maximum 10000 blocks"},
    ],
)
def test_si_es_demasiado_no_se_cambia_de_nodo(error: dict[str, str]) -> None:
    """El otro nodo tiene el mismo tope: lo que hay que hacer es pedir menos bloques."""
    principal, reserva = NodoFalso(lambda _: {"error": error}), NodoFalso(sin_eventos)
    with pytest.raises(getlogs.RangoDemasiadoGrande):
        getlogs.NodosDeEventos([principal, reserva]).eventos(FILTRO, 1, 1)
    assert not reserva.pedidas


# ------------------------------------------------------------------------------------- trocear


def nodo_con_tope(cabe: int, pedidos: list[tuple[int, int]]) -> Callable[[int, int], list[int]]:
    """Solo da ``cabe`` bloques de una vez. Devuelve sus números y apunta lo que le piden."""

    def pedir(desde: int, hasta: int) -> list[int]:
        pedidos.append((desde, hasta))
        assert len(pedidos) < 10_000, "no para de pedir"
        if hasta - desde + 1 > cabe:
            raise getlogs.RangoDemasiadoGrande
        return list(range(desde, hasta + 1))

    return pedir


def test_trocear_si_cabe_pregunta_una_sola_vez() -> None:
    pedidos: list[tuple[int, int]] = []
    assert getlogs.trocear(nodo_con_tope(10, pedidos), 5, 14) == list(range(5, 15))
    assert pedidos == [(5, 14)]


def test_trocear_parte_en_dos_hasta_que_cabe() -> None:
    pedidos: list[tuple[int, int]] = []
    assert getlogs.trocear(nodo_con_tope(3, pedidos), 10, 20) == list(range(10, 21))
    assert len(pedidos) <= 7  # partiendo por la mitad; de uno en uno serían 12


def test_trocear_si_no_cabe_ni_un_bloque_da_error() -> None:
    with pytest.raises(getlogs.RangoDemasiadoGrande):
        getlogs.trocear(nodo_con_tope(0, []), 1, 100)


@given(st.integers(0, 10**8), st.integers(1, 300), st.integers(1, 50))
def test_trocear_da_cada_bloque_una_vez_y_en_orden(desde: int, cuantos: int, cabe: int) -> None:
    hasta = desde + cuantos - 1
    assert getlogs.trocear(nodo_con_tope(cabe, []), desde, hasta) == list(range(desde, hasta + 1))


def test_eventos_junta_los_trozos() -> None:
    def responder(llamada: Llamada) -> Respuesta:
        filtro = llamada[1][0]
        desde, hasta = int(filtro["fromBlock"], 16), int(filtro["toBlock"], 16)
        if hasta - desde + 1 > 2:
            return {"error": {"message": "query exceeds max results 20000"}}
        return {"result": [un_log(b, 0) for b in range(desde, hasta + 1)]}

    tabla = getlogs.NodosDeEventos([NodoFalso(responder)]).eventos({("0xaa",): ["0x01"]}, 1, 9)
    assert tabla["bloque"].to_pylist() == list(range(1, 10))
