"""Llamadas JSON-RPC en lote a un nodo de Ethereum/Base, con reintentos ante límites de velocidad.

Un lote JSON-RPC envía varias preguntas en una sola petición HTTP. Los proveedores gratuitos
(Alchemy) limitan las unidades de cómputo por segundo: cuando se superan, responden 429, a veces
para todo el lote y a veces solo para algunos elementos. En ambos casos se reintentan solo los
elementos pendientes, con espera exponencial.

La URL puede contener una clave de API: nunca se incluye en los mensajes de error.
"""

import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx

LIMITE_PETICIONES = 429  # código HTTP y JSON-RPC de «demasiadas peticiones»

Llamada = tuple[str, list[Any]]
"""(método, parámetros), por ejemplo ("eth_getBlockByNumber", ["0x10", False])."""

Respuesta = dict[str, Any]
"""Respuesta JSON-RPC de un elemento: tiene "result" o "error"."""

LlamarLote = Callable[[Sequence[Llamada]], list[Respuesta]]


def cliente_rpc(
    url: str,
    lote: int = 20,
    timeout: float = 30.0,
    reintentos: int = 6,
    pausa_base: float = 1.0,
    espera: Callable[[float], None] = time.sleep,
    transport: httpx.BaseTransport | None = None,
) -> LlamarLote:
    """Devuelve una función que ejecuta llamadas en lotes y las responde en el mismo orden.

    Los errores que no son de velocidad (por ejemplo, un contrato que revierte) se devuelven
    tal cual en la respuesta de ese elemento: decide quien llama.
    ``espera`` y ``transport`` solo se cambian en los tests, para no dormir ni usar la red.
    """

    def enviar(cliente: httpx.Client, ids: Sequence[int], llamadas: Sequence[Llamada]) -> Any:
        cuerpo = [
            {"jsonrpc": "2.0", "id": i, "method": m, "params": p}
            for i, (m, p) in zip(ids, llamadas, strict=True)
        ]
        try:
            r = cliente.post(url, json=cuerpo)
        except httpx.HTTPError as e:
            raise RuntimeError(f"Fallo de red en la llamada RPC: {type(e).__name__}") from None
        if r.status_code == LIMITE_PETICIONES:
            return None
        if r.is_error:
            raise RuntimeError(f"El RPC respondió {r.status_code}")
        return r.json()

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        respuestas: dict[int, Respuesta] = {}
        with httpx.Client(timeout=timeout, transport=transport) as cliente:
            for inicio in range(0, len(llamadas), lote):
                pendientes = list(range(inicio, min(inicio + lote, len(llamadas))))
                for intento in range(reintentos + 1):
                    datos = enviar(cliente, pendientes, [llamadas[i] for i in pendientes])
                    limitados = pendientes if datos is None else []
                    for res in datos or []:
                        error = res.get("error")
                        if error and error.get("code") == LIMITE_PETICIONES:
                            limitados.append(int(res["id"]))
                        else:
                            respuestas[int(res["id"])] = res
                    if not limitados:
                        break
                    if intento == reintentos:
                        raise RuntimeError(
                            f"Límite de peticiones del RPC: {len(limitados)} llamadas sin "
                            f"respuesta tras {reintentos} reintentos"
                        )
                    espera(pausa_base * 2**intento)
                    pendientes = limitados
        return [respuestas[i] for i in range(len(llamadas))]

    return llamar
