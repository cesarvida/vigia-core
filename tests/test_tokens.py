import json
from collections.abc import Sequence

import httpx

from vigia import rpc, tokens
from vigia.rpc import Llamada, Respuesta


def string_abi(texto: str) -> str:
    """Cómo devuelve un contrato un string: posición (32), longitud y bytes rellenos."""
    b = texto.encode()
    relleno = b.ljust((len(b) + 31) // 32 * 32, b"\x00")
    return "0x" + f"{32:064x}" + f"{len(b):064x}" + relleno.hex()


def test_decodifica_string_abi() -> None:
    assert tokens.decodificar_texto(string_abi("USDC")) == "USDC"
    largo = tokens.decodificar_texto(string_abi("Wrapped Ether muy largo " * 3))
    assert largo is not None
    assert largo.startswith("Wrapped")


def test_decodifica_bytes32_antiguo() -> None:
    assert tokens.decodificar_texto("0x" + b"MKR".ljust(32, b"\x00").hex()) == "MKR"


def test_texto_ilegible_da_none() -> None:
    assert tokens.decodificar_texto("0x1234") is None


def test_leer_tokens() -> None:
    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        respuestas: list[Respuesta] = []
        for _, (peticion, _bloque) in llamadas:
            direccion, selector = peticion["to"], peticion["data"]
            if direccion.endswith("dead"):  # contrato que no responde
                respuestas.append({"error": {"code": 3, "message": "execution reverted"}})
            elif selector == tokens.SELECTOR_DECIMALS:
                respuestas.append({"result": f"0x{6:064x}"})
            else:
                respuestas.append({"result": string_abi("USDC")})
        return respuestas

    tabla = tokens.leer_tokens(llamar, ["0xAAAA", "0xaaaa", "0xdead"])
    assert tabla.to_dicts() == [
        {"direccion": "0xaaaa", "simbolo": "USDC", "decimales": 6},
        {"direccion": "0xdead", "simbolo": None, "decimales": None},
    ]


def test_rpc_respeta_el_orden_y_pasa_los_errores_normales() -> None:
    def servidor(peticion: httpx.Request) -> httpx.Response:
        lote = json.loads(peticion.content)
        return httpx.Response(
            200,
            json=[
                {"id": p["id"], "error": {"code": 3, "message": "revert"}}
                if p["params"][0] == "falla"
                else {"id": p["id"], "result": p["params"][0]}
                for p in reversed(lote)  # el nodo puede responder desordenado
            ],
        )

    llamar = rpc.cliente_rpc("https://rpc.ejemplo", lote=2, transport=httpx.MockTransport(servidor))
    res = llamar(
        [("eco", ["a"]), ("eco", ["falla"]), ("eco", ["c"]), ("eco", ["d"]), ("eco", ["e"])]
    )
    assert [r.get("result") for r in res] == ["a", None, "c", "d", "e"]
    assert res[1]["error"]["code"] == 3
