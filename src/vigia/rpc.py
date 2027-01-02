"""Llamadas JSON-RPC en lote a un nodo de Ethereum/Base, con reintentos y nodos de respaldo.

Un lote JSON-RPC envía varias preguntas en una sola petición HTTP. Puede fallar de tres maneras:
- Un fallo pasajero: se corta la red, el servidor está caído (5xx) o le hemos hecho demasiadas
  peticiones (429, a veces solo en algunos elementos del lote). Se reintenta lo que falte,
  esperando cada vez el doble.
- El nodo no nos acepta (401, 403...): no sirve de nada insistir, se pasa al siguiente.
- El contrato falla (*revert*). No es culpa del nodo: se devuelve tal cual y decide quien llama.

La URL puede contener una clave de API: nunca se incluye en los mensajes de error.
"""

import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx

HTTP_PASAJEROS = {408, 429}  # además de todos los 5xx
LIMITE_PETICIONES = {429, -32005, -32007, -32011}
"""Códigos JSON-RPC: el de Alchemy, el del estándar y los dos de mainnet.base.org."""

ABRIR = 3.0
"""Segundos para abrir una conexión, que suele tardar 0,1. Un nodo tiene varias direcciones y alguna
no contesta: sin este tope, Windows insiste 21 segundos antes de probar la siguiente. Pasaba en una
de cada 18 conexiones (medido el 2-ene-2027)."""

Llamada = tuple[str, list[Any]]
"""(método, parámetros), por ejemplo ("eth_getBlockByNumber", ["0x10", False])."""

Respuesta = dict[str, Any]
"""Respuesta JSON-RPC de un elemento: tiene "result" o "error"."""

LlamarLote = Callable[[Sequence[Llamada]], list[Respuesta]]


class _FalloPasajero(Exception):
    """Puede arreglarse solo: se reintenta."""


class _NodoNoSirve(Exception):
    """El nodo rechaza la petición: insistir no sirve de nada."""


def _enviar(
    cliente: httpx.Client, url: str, ids: Sequence[int], llamadas: Sequence[Llamada]
) -> list[Respuesta]:
    cuerpo = [
        {"jsonrpc": "2.0", "id": i, "method": llamadas[i][0], "params": llamadas[i][1]} for i in ids
    ]
    try:
        r = cliente.post(url, json=cuerpo)
    except httpx.HTTPError as e:
        raise _FalloPasajero(f"fallo de red ({type(e).__name__})") from None
    if r.status_code in HTTP_PASAJEROS or r.is_server_error:
        raise _FalloPasajero(f"el nodo respondió {r.status_code}")
    if r.is_error:
        raise _NodoNoSirve(f"el nodo respondió {r.status_code}")
    try:
        datos = r.json()
    except ValueError:
        raise _FalloPasajero("el nodo no respondió con JSON") from None
    if not isinstance(datos, list):  # un error que afecta a todo el lote
        raise _FalloPasajero("el nodo no respondió con una lista")
    return [d for d in datos if isinstance(d, dict)]


def cliente_rpc(
    nodos: str | Sequence[str],
    lote: int = 20,
    timeout: float = 30.0,
    reintentos: int = 6,
    pausa_base: float = 1.0,
    espera: Callable[[float], None] = time.sleep,
    transport: httpx.BaseTransport | None = None,
    recordar: bool = False,
) -> LlamarLote:
    """Devuelve una función que ejecuta llamadas en lotes y las responde en el mismo orden.

    ``nodos`` son las URL de los nodos, por orden de preferencia: a uno se le pregunta solo lo que
    no hayan podido responder los anteriores, tras todos sus reintentos. Con ``recordar``, el que
    responde pasa a ser el primero: así, con uno caído, no se le vuelve a esperar en cada llamada.
    ``espera`` y ``transport`` solo se cambian en los tests, para no dormir ni usar la red.
    """
    urls = [nodos] if isinstance(nodos, str) else list(nodos)
    # Uno para todas las llamadas: las seguidas aprovechan la conexión ya abierta. Lo pueden usar
    # varios hilos, y si pasa 5 segundos sin usarse, httpx abre otra
    plazos = httpx.Timeout(timeout, connect=min(timeout, ABRIR))
    cliente = httpx.Client(timeout=plazos, transport=transport)

    def preguntar(
        url: str,
        ids: Sequence[int],
        llamadas: Sequence[Llamada],
        respuestas: dict[int, Respuesta],
    ) -> str:
        """Le pregunta a un nodo lo que falte y apunta lo que responda en ``respuestas``.

        Devuelve el último fallo, o un texto vacío si ya está todo respondido.
        """
        fallo = ""
        for intento in range(reintentos + 1):
            if intento:
                espera(pausa_base * 2 ** (intento - 1))
            faltan = {i for i in ids if i not in respuestas}
            try:
                datos = _enviar(cliente, url, sorted(faltan), llamadas)
            except _NodoNoSirve as e:
                return str(e)
            except _FalloPasajero as e:
                fallo = str(e)
                continue
            fallo = "respuesta incompleta"
            for res in datos:
                error = res.get("error")
                if isinstance(error, dict) and error.get("code") in LIMITE_PETICIONES:
                    fallo = "límite de peticiones"
                elif res.get("id") in faltan and (error or "result" in res):
                    respuestas[res["id"]] = res
            if all(i in respuestas for i in ids):
                return ""
        return fallo

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        respuestas: dict[int, Respuesta] = {}
        for inicio in range(0, len(llamadas), lote):
            ids = range(inicio, min(inicio + lote, len(llamadas)))
            fallos = []
            for url in urls:
                fallo = preguntar(url, ids, llamadas, respuestas)
                if not fallo:
                    if recordar:
                        urls.remove(url)
                        urls.insert(0, url)
                    break
                fallos.append(fallo)
            else:
                raise RuntimeError(f"Ningún nodo respondió a la llamada: {'; '.join(fallos)}")
        return [respuestas[i] for i in range(len(llamadas))]

    return llamar
