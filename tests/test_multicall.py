from collections.abc import Sequence

import pytest
from ayudas import nodo_falso, palabra, siempre

from vigia import multicall
from vigia.rpc import Llamada, Respuesta

A, B = "0x" + "11" * 20, "0x" + "22" * 20

# Generados con eth-abi, otra biblioteca: así no se comprueba nuestro código consigo mismo.
LLAMADA = (
    "0000000000000000000000000000000000000000000000000000000000000020"
    "0000000000000000000000000000000000000000000000000000000000000002"
    "0000000000000000000000000000000000000000000000000000000000000040"
    "00000000000000000000000000000000000000000000000000000000000000e0"
    "0000000000000000000000001111111111111111111111111111111111111111"
    "0000000000000000000000000000000000000000000000000000000000000001"
    "0000000000000000000000000000000000000000000000000000000000000060"
    "0000000000000000000000000000000000000000000000000000000000000004"
    "313ce56700000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000002222222222222222222222222222222222222222"
    "0000000000000000000000000000000000000000000000000000000000000001"
    "0000000000000000000000000000000000000000000000000000000000000060"
    "0000000000000000000000000000000000000000000000000000000000000028"
    "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
    "2021222324252627000000000000000000000000000000000000000000000000"
)
RESPUESTA = (
    "0000000000000000000000000000000000000000000000000000000000000020"
    "0000000000000000000000000000000000000000000000000000000000000003"
    "0000000000000000000000000000000000000000000000000000000000000060"
    "00000000000000000000000000000000000000000000000000000000000000e0"
    "0000000000000000000000000000000000000000000000000000000000000140"
    "0000000000000000000000000000000000000000000000000000000000000001"
    "0000000000000000000000000000000000000000000000000000000000000040"
    "0000000000000000000000000000000000000000000000000000000000000020"
    "0000000000000000000000000000000000000000000000000000000000000006"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000040"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000001"
    "0000000000000000000000000000000000000000000000000000000000000040"
    "0000000000000000000000000000000000000000000000000000000000000003"
    "0102030000000000000000000000000000000000000000000000000000000000"
)


def test_codifica_como_la_biblioteca_de_referencia() -> None:
    datos = multicall.codificar([(A, "0x313ce567"), (B, "0x" + bytes(range(40)).hex())])
    assert datos == "0x82ad56cb" + LLAMADA


def test_decodifica_como_la_biblioteca_de_referencia() -> None:
    esperado = ["0x" + palabra(6), None, "0x010203"]  # la segunda lectura falló
    assert multicall.decodificar("0x" + RESPUESTA, 3) == esperado


def test_respuesta_rara_da_error() -> None:
    with pytest.raises(ValueError, match="3 respuestas a 2 lecturas"):
        multicall.decodificar("0x" + RESPUESTA, 2)
    with pytest.raises(ValueError, match="cortada"):
        multicall.decodificar("0x" + RESPUESTA[:-64], 3)


def numero(contrato: str, _: str) -> str:
    """Contrato que responde con su propia dirección."""
    return "0x" + palabra(contrato)


def direcciones(n: int) -> list[multicall.Lectura]:
    return [(f"0x{i:040x}", "0x") for i in range(n)]


def test_reparte_en_lotes_y_conserva_el_orden() -> None:
    pedidas: list[Llamada] = []
    r = multicall.leer(nodo_falso(numero, pedidas), direcciones(450), bloque=16)
    assert r == ["0x" + palabra(i) for i in range(450)]
    assert len(pedidas) == 3  # 450 lecturas en 3 llamadas
    assert {params[1] for _, params in pedidas} == {"0x10"}


def test_sin_lecturas_no_llama_al_nodo() -> None:
    pedidas: list[Llamada] = []
    assert multicall.leer(nodo_falso(numero, pedidas), []) == []
    assert pedidas == []


def test_un_contrato_que_tumba_el_lote_se_queda_solo() -> None:
    """El contrato 77 gasta todo el gas: falla cualquier llamada que lo incluya."""
    normal = nodo_falso(numero)
    malo = palabra(77)

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        return [
            {"error": {"code": -32000, "message": "out of gas"}}
            if malo in ll[1][0]["data"]
            else normal([ll])[0]
            for ll in llamadas
        ]

    r = multicall.leer(llamar, direcciones(200))
    assert r[77] is None
    assert [x for x in r if x is not None] == ["0x" + palabra(i) for i in range(200) if i != 77]


def test_si_el_nodo_no_tiene_el_bloque_da_error_y_no_insiste() -> None:
    """Sin esta comprobación, partiría el lote hasta el final y gastaría cientos de llamadas."""
    llamadas_hechas = 0

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        nonlocal llamadas_hechas
        llamadas_hechas += len(llamadas)
        return [{"error": {"code": -32000, "message": "missing trie node"}} for _ in llamadas]

    with pytest.raises(RuntimeError, match="missing trie node"):
        multicall.leer(llamar, direcciones(200), bloque=1)
    assert llamadas_hechas == 2


def test_leer_todas_no_admite_fallos() -> None:
    assert multicall.leer_todas(nodo_falso(numero), [(A, "0x")]) == ["0x" + palabra(A)]
    for respuesta in (None, "0x", "0x" + palabra(1)):  # falla, no hay contrato, faltan palabras
        with pytest.raises(RuntimeError, match=f"{A} no respondió"):
            multicall.leer_todas(nodo_falso(siempre(respuesta)), [(A, "0x")], palabras_min=2)
