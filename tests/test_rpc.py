import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from vigia import rpc

Responder = Callable[[httpx.Request], httpx.Response]


def eco(peticion: httpx.Request) -> httpx.Response:
    """Nodo que devuelve el primer parámetro de cada llamada, desordenados."""
    lote = json.loads(peticion.content)
    return httpx.Response(
        200, json=[{"id": p["id"], "result": p["params"][0]} for p in reversed(lote)]
    )


def cliente(
    responder: Responder, *nodos: str, **opciones: Any
) -> tuple[rpc.LlamarLote, list[float]]:
    esperas: list[float] = []
    urls = list(nodos) or ["https://rpc.ejemplo"]
    transporte = httpx.MockTransport(responder)
    return rpc.cliente_rpc(urls, espera=esperas.append, transport=transporte, **opciones), esperas


def test_respeta_el_orden_y_pasa_los_errores_de_los_contratos() -> None:
    def responder(peticion: httpx.Request) -> httpx.Response:
        respuestas = eco(peticion).json()
        for r in respuestas:
            if r["result"] == "falla":
                r["error"] = {"code": 3, "message": "execution reverted"}
                del r["result"]
        return httpx.Response(200, json=respuestas)

    llamar, esperas = cliente(responder, lote=2)
    res = llamar([("eco", [x]) for x in ("a", "falla", "c", "d", "e")])
    assert [r.get("result") for r in res] == ["a", None, "c", "d", "e"]
    assert res[1]["error"]["code"] == 3
    assert esperas == []  # un contrato que falla no se reintenta


@pytest.mark.parametrize(
    "fallo",
    [
        httpx.ConnectError("sin red"),
        httpx.ReadTimeout("lento"),
        httpx.Response(503),
        httpx.Response(429),
        httpx.Response(200, text="<html>mantenimiento</html>"),
        httpx.Response(200, json={"error": {"code": -32603, "message": "internal error"}}),
        httpx.Response(200, json=[]),  # no responde a nada
        httpx.Response(200, json=[{"id": 0, "error": {"code": -32005, "message": "limit"}}]),
        httpx.Response(200, json=[{"id": 0, "error": {"code": -32007, "message": "25/second"}}]),
        httpx.Response(200, json=[{"id": 0, "error": {"code": -32011, "message": "rate limit"}}]),
    ],
    ids=lambda f: f"{type(f).__name__} {getattr(f, 'status_code', '')}",
)
def test_reintenta_los_fallos_pasajeros(fallo: httpx.Response | Exception) -> None:
    intentos = 0

    def responder(peticion: httpx.Request) -> httpx.Response:
        nonlocal intentos
        intentos += 1
        if intentos > 2:
            return eco(peticion)
        if isinstance(fallo, Exception):
            raise fallo
        return fallo

    llamar, esperas = cliente(responder)
    assert llamar([("eco", ["a"])]) == [{"id": 0, "result": "a"}]
    assert esperas == [1.0, 2.0]


def test_solo_vuelve_a_pedir_lo_que_falta() -> None:
    pedidos: list[list[str]] = []

    def responder(peticion: httpx.Request) -> httpx.Response:
        pedidos.append([p["params"][0] for p in json.loads(peticion.content)])
        respuestas = eco(peticion).json()
        return httpx.Response(200, json=respuestas[1:] if len(pedidos) == 1 else respuestas)

    llamar, _ = cliente(responder)
    assert [r["result"] for r in llamar([("eco", [x]) for x in "abc"])] == ["a", "b", "c"]
    assert pedidos == [["a", "b", "c"], ["c"]]  # la primera vez no respondió a «c»


def test_si_un_nodo_no_responde_pregunta_al_siguiente() -> None:
    visitados: list[str] = []

    def responder(peticion: httpx.Request) -> httpx.Response:
        visitados.append(peticion.url.host)
        return httpx.Response(500) if peticion.url.host == "malo" else eco(peticion)

    llamar, esperas = cliente(responder, "https://malo", "https://bueno", reintentos=2)
    assert llamar([("eco", ["a"])])[0]["result"] == "a"
    assert visitados == ["malo"] * 3 + ["bueno"]
    assert esperas == [1.0, 2.0]


def test_si_un_nodo_no_nos_acepta_pasa_al_siguiente_sin_esperar() -> None:
    def responder(peticion: httpx.Request) -> httpx.Response:
        return httpx.Response(401) if peticion.url.host == "malo" else eco(peticion)

    llamar, esperas = cliente(responder, "https://malo", "https://bueno")
    assert llamar([("eco", ["a"])])[0]["result"] == "a"
    assert esperas == []


@pytest.mark.parametrize("codigo", [401, 429, 500])
def test_la_clave_no_sale_en_los_errores(codigo: int) -> None:
    llamar, _ = cliente(lambda r: httpx.Response(codigo), "https://rpc.ejemplo/v2/CLAVE-SECRETA")
    with pytest.raises(RuntimeError, match=str(codigo)) as e:
        llamar([("eco", ["a"])])
    assert "CLAVE-SECRETA" not in str(e.value)
    assert e.value.__cause__ is None


@pytest.mark.parametrize(
    ("recordar", "despues"),
    [(True, ["respaldo"]), (False, ["principal", "principal", "respaldo"])],
)
def test_recordando_empieza_por_el_nodo_que_contesta(recordar: bool, despues: list[str]) -> None:
    """Con el principal caído, no se le vuelve a esperar en cada llamada."""
    preguntados: list[str] = []
    caidos = {"principal"}

    def responder(peticion: httpx.Request) -> httpx.Response:
        preguntados.append(peticion.url.host)
        if peticion.url.host in caidos:
            raise httpx.ConnectTimeout("no contesta")
        return eco(peticion)

    nodos = ("https://principal", "https://respaldo")
    llamar, _ = cliente(responder, *nodos, reintentos=1, recordar=recordar)
    llamar([("eco", ["a"])])
    assert preguntados == ["principal", "principal", "respaldo"]
    preguntados.clear()
    llamar([("eco", ["b"])])
    assert preguntados == despues

    caidos.symmetric_difference_update({"principal", "respaldo"})  # se cambian los papeles
    llamar([("eco", ["c"])])
    preguntados.clear()
    llamar([("eco", ["d"])])
    assert preguntados == ["principal"]


@pytest.mark.parametrize(("timeout", "abrir"), [(30.0, 3.0), (2.0, 2.0)])
def test_abrir_la_conexion_tiene_un_plazo_mas_corto(timeout: float, abrir: float) -> None:
    """Una dirección que no contesta no puede gastar todo el plazo de la respuesta."""
    plazos = []

    def responder(peticion: httpx.Request) -> httpx.Response:
        plazos.append(peticion.extensions["timeout"])
        return eco(peticion)

    llamar, _ = cliente(responder, timeout=timeout)
    llamar([("eco", ["a"])])
    assert [(p["connect"], p["read"]) for p in plazos] == [(abrir, timeout)]


def test_las_llamadas_seguidas_aprovechan_la_conexion() -> None:
    """Abrir una cuesta tiempo y a veces se atasca: con un servidor de verdad, solo se abre una."""
    abiertas = []

    class Nodo(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            abiertas.append(1)
            super().setup()

        def do_POST(self) -> None:
            pedido = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            cuerpo = json.dumps([{"id": p["id"], "result": "0x1"} for p in pedido]).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *_: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Nodo) as servidor:
        servidor.daemon_threads = True
        servidor.block_on_close = False
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        llamar = rpc.cliente_rpc(f"http://127.0.0.1:{servidor.server_port}")
        for _ in range(3):
            assert llamar([("eth_chainId", [])])[0]["result"] == "0x1"
        servidor.shutdown()
    assert len(abiertas) == 1
