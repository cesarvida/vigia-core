"""Eventos con ``eth_getLogs``, la llamada que tiene cualquier nodo.

Los nodos gratuitos ponen límites (comprobados el 23-dic-2026):
- PublicNode admite como mucho 10 contratos por petición.
- Ni PublicNode ni Tenderly devuelven más de 20.000 eventos de una vez: dan un error y hay que
  pedir menos bloques.
- Si se piden bloques que el nodo todavía no tiene, dan un error. No contestan a medias, así que no
  se puede dar por leído un bloque que nadie ha servido.

Se pasa al nodo de reserva si el primero no contesta, va atrasado o manda algo que no vale.
"""

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pyarrow as pa

from vigia.indexer.masiva import ESQUEMA, Filtro
from vigia.rpc import Llamada, LlamarLote, Respuesta

CONTRATOS_POR_PETICION = 10

DEMASIADO = ("max results", "returned more than", "range too large")
"""Trozos del mensaje con el que PublicNode y Tenderly piden un rango más corto. El código del error
(-32602) no sirve para distinguirlo: es el mismo que con cualquier parámetro que no les vale."""

Log = Mapping[str, Any]
"""Un log tal como lo da ``eth_getLogs``: los números y los bytes, en hexadecimal."""


class RangoDemasiadoGrande(Exception):
    """El nodo no puede devolver tanto de una vez: hay que pedir menos bloques."""


def trocear[T](pedir: Callable[[int, int], list[T]], desde: int, hasta: int) -> list[T]:
    """Lo que devuelve ``pedir`` para los bloques ``desde`` a ``hasta`` (ambos incluidos).

    Si ``pedir`` lanza ``RangoDemasiadoGrande``, hay que partir el rango en dos mitades y pedirlas
    por separado, tantas veces como haga falta. El resultado va en orden de bloque, sin saltarse
    ninguno ni repetirlo. Si ni un solo bloque cabe, se deja salir la excepción.
    """
    try:
        return pedir(desde, hasta)
    except RangoDemasiadoGrande:
        if desde == hasta:  # un solo bloque ya no se puede partir
            raise
        mitad = (desde + hasta) // 2
        return trocear(pedir, desde, mitad) + trocear(pedir, mitad + 1, hasta)


def _llamadas(filtro: Filtro, desde: int, hasta: int) -> list[Llamada]:
    """Una petición por cada 10 contratos que comparten eventos.

    Un grupo sin contratos no se pide: para el nodo, una lista de contratos vacía son todos.
    """
    paso = CONTRATOS_POR_PETICION
    return [
        (
            "eth_getLogs",
            [
                {
                    "fromBlock": hex(desde),
                    "toBlock": hex(hasta),
                    "address": list(contratos[i : i + paso]),
                    "topics": [list(topics0)],
                }
            ],
        )
        for contratos, topics0 in filtro.items()
        for i in range(0, len(contratos), paso)
    ]


def _resultado(respuesta: Respuesta) -> Any:
    error = respuesta.get("error")
    if not error:
        return respuesta["result"]
    texto = f"{error.get('message', '')} {error.get('data', '')}".strip()
    if any(trozo in texto.lower() for trozo in DEMASIADO):
        raise RangoDemasiadoGrande(texto)
    raise RuntimeError(texto)


def _binario(hexadecimal: str) -> bytes:
    return bytes.fromhex(hexadecimal.removeprefix("0x"))


def normalizar(logs: Sequence[Log]) -> pa.Table:
    """Logs de ``eth_getLogs`` → la misma tabla que da la descarga masiva, en orden de cadena."""
    for log in logs:
        if "blockTimestamp" not in log:
            bloque = int(log["blockNumber"], 16)
            raise RuntimeError(f"El nodo no dio la hora del bloque {bloque:,}")
    temas = [[_binario(t) for t in log["topics"]] + [None] * 4 for log in logs]
    columnas = {
        "bloque": pa.array([int(x["blockNumber"], 16) for x in logs], pa.int64()),
        "ts": pa.array([int(x["blockTimestamp"], 16) for x in logs], pa.int64()),
        "log_index": pa.array([int(x["logIndex"], 16) for x in logs], pa.int32()),
        "tx_hash": pa.array([_binario(x["transactionHash"]) for x in logs], pa.binary()),
        "direccion": pa.array([_binario(x["address"]) for x in logs], pa.binary()),
        **{f"topic{i}": pa.array([t[i] for t in temas], pa.binary()) for i in range(4)},
        "data": pa.array([_binario(x["data"]) for x in logs], pa.binary()),
    }
    tabla = pa.table(columnas, schema=ESQUEMA)
    return tabla.sort_by([("bloque", "ascending"), ("log_index", "ascending")])


def _tabla(resultados: list[Any]) -> pa.Table:
    """Las respuestas de varios ``eth_getLogs`` en una tabla. ``RuntimeError`` si alguna no vale."""
    try:
        return normalizar([log for logs in resultados for log in logs])
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        raise RuntimeError(f"El nodo mandó algo que no se entiende ({type(e).__name__})") from None


class NodosDeEventos:
    """Pide eventos a varios nodos, por orden de preferencia: al siguiente solo si falla uno."""

    def __init__(self, nodos: Sequence[LlamarLote]) -> None:
        self.nodos = list(nodos)

    def _preguntar[T](self, llamadas: Sequence[Llamada], leer: Callable[[list[Any]], T]) -> T:
        """Lo que ``leer`` saca de las respuestas del primer nodo que conteste bien.

        ``leer`` lanza ``RuntimeError`` si lo contestado no sirve: entonces se prueba el siguiente.
        """
        fallos = []
        for llamar in self.nodos:
            try:
                return leer([_resultado(r) for r in llamar(llamadas)])
            except RuntimeError as e:
                fallos.append(str(e))
        raise RuntimeError(f"Ningún nodo dio los eventos: {'; '.join(fallos)}")

    def ultimo_bloque(self, minimo: int = 0) -> int:
        """El último bloque del primer nodo que llegue al menos hasta ``minimo``.

        Un nodo que se queda parado sigue contestando: sin esto no se preguntaría al de reserva.
        """

        def leer(resultados: list[Any]) -> int:
            numero = int(resultados[0], 16)
            if numero < minimo:
                raise RuntimeError(f"el nodo va atrasado: está en el bloque {numero:,}")
            return numero

        return self._preguntar([("eth_blockNumber", [])], leer)

    def eventos(self, filtro: Filtro, desde: int, hasta: int) -> pa.Table:
        """Los eventos que cumplen ``filtro`` de ``desde`` a ``hasta``, ambos incluidos."""

        def pedir(primero: int, ultimo: int) -> list[pa.Table]:
            llamadas = _llamadas(filtro, primero, ultimo)
            if not llamadas:
                raise RuntimeError("No hay contratos que seguir")
            return [self._preguntar(llamadas, _tabla)]

        return pa.concat_tables(trocear(pedir, desde, hasta))
