"""Conversión de número de bloque a marca de tiempo en Base.

Base no tiene un tiempo de bloque fijo a lo largo de su historia (pasó de 2 s a 0,2 s en
noviembre de 2026), así que nunca se convierte con una constante: se guarda una tabla de
marcas de tiempo reales y se interpola linealmente entre ellas.

La tabla se construye con un muestreo adaptativo:
1. Se lee la marca de tiempo de un bloque de cada ``paso`` (por defecto, 10.000).
2. En los tramos donde el ritmo de bloques cambia respecto al tramo vecino, se vuelve a
   muestrear con ``paso_fino`` (por defecto, 100) para localizar el cambio con precisión.
"""

import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import numpy.typing as npt
import polars as pl

LectorMarcas = Callable[[Sequence[int]], dict[int, int]]
"""Recibe números de bloque y devuelve {bloque: marca de tiempo Unix en segundos}."""

ESQUEMA = {"bloque": pl.Int64, "ts": pl.Int64}


LIMITE_PETICIONES = 429  # código HTTP y JSON-RPC de «demasiadas peticiones»


def lector_rpc(
    url: str,
    lote: int = 20,
    timeout: float = 30.0,
    reintentos: int = 6,
    pausa_base: float = 1.0,
    espera: Callable[[float], None] = time.sleep,
    transport: httpx.BaseTransport | None = None,
) -> LectorMarcas:
    """Crea un lector de marcas de tiempo que usa ``eth_getBlockByNumber`` en lotes JSON-RPC.

    Si el proveedor limita la velocidad (429), reintenta solo los bloques pendientes con
    espera exponencial: ``pausa_base``, el doble, el cuádruple… hasta ``reintentos`` veces.

    La URL puede contener una clave de API: nunca se incluye en los mensajes de error.
    ``espera`` y ``transport`` solo se cambian en los tests, para no dormir ni usar la red.
    """

    def pedir(cliente: httpx.Client, bloques: Sequence[int]) -> list[dict[str, Any]] | None:
        """Respuestas del lote, o None si el proveedor ha limitado todo el lote."""
        peticion = [
            {"jsonrpc": "2.0", "id": b, "method": "eth_getBlockByNumber", "params": [hex(b), False]}
            for b in bloques
        ]
        try:
            r = cliente.post(url, json=peticion)
        except httpx.HTTPError as e:
            raise RuntimeError(f"Fallo de red leyendo bloques: {type(e).__name__}") from None
        if r.status_code == LIMITE_PETICIONES:
            return None
        if r.is_error:
            raise RuntimeError(f"El RPC respondió {r.status_code} leyendo bloques")
        respuesta: list[dict[str, Any]] = r.json()
        return respuesta

    def leer(bloques: Sequence[int]) -> dict[int, int]:
        marcas: dict[int, int] = {}
        with httpx.Client(timeout=timeout, transport=transport) as cliente:
            for i in range(0, len(bloques), lote):
                pendientes = list(bloques[i : i + lote])
                for intento in range(reintentos + 1):
                    respuesta = pedir(cliente, pendientes)
                    limitados = pendientes if respuesta is None else []
                    for res in respuesta or []:
                        error = res.get("error")
                        if error and error.get("code") == LIMITE_PETICIONES:
                            limitados.append(int(res["id"]))
                        elif error or res.get("result") is None:
                            raise RuntimeError(
                                f"El RPC no devolvió el bloque {res.get('id')}: {error}"
                            )
                        else:
                            marcas[int(res["id"])] = int(res["result"]["timestamp"], 16)
                    if not limitados:
                        break
                    if intento == reintentos:
                        raise RuntimeError(
                            f"Límite de peticiones del RPC: {len(limitados)} bloques sin leer "
                            f"tras {reintentos} reintentos"
                        )
                    espera(pausa_base * 2**intento)
                    pendientes = limitados
        return marcas

    return leer


def _rejilla(desde: int, hasta: int, paso: int) -> list[int]:
    """Bloques de ``desde`` a ``hasta`` cada ``paso``, incluyendo siempre ``hasta``."""
    bloques = list(range(desde, hasta, paso))
    bloques.append(hasta)
    return bloques


def _tramos_irregulares(bloques: Sequence[int], ts: Sequence[int], tolerancia: float) -> list[int]:
    """Índices de los tramos cuyo ritmo (segundos por bloque) difiere del de algún tramo vecino.

    El tramo i va de ``bloques[i]`` a ``bloques[i + 1]``.
    """
    ritmos = [(ts[i + 1] - ts[i]) / (bloques[i + 1] - bloques[i]) for i in range(len(bloques) - 1)]
    irregulares: set[int] = set()
    for i in range(len(ritmos) - 1):
        a, b = ritmos[i], ritmos[i + 1]
        if abs(a - b) > tolerancia * max(a, b):
            irregulares.update((i, i + 1))
    return sorted(irregulares)


def construir_tabla(
    leer: LectorMarcas,
    desde: int,
    hasta: int,
    paso: int = 10_000,
    paso_fino: int = 100,
    tolerancia: float = 0.05,
) -> pl.DataFrame:
    """Construye la tabla bloque → marca de tiempo entre ``desde`` y ``hasta`` (ambos incluidos)."""
    if hasta <= desde:
        raise ValueError("hasta debe ser mayor que desde")
    gruesos = _rejilla(desde, hasta, paso)
    marcas = leer(gruesos)
    ts = [marcas[b] for b in gruesos]

    extra: list[int] = []
    for i in _tramos_irregulares(gruesos, ts, tolerancia):
        extra.extend(range(gruesos[i] + paso_fino, gruesos[i + 1], paso_fino))
    if extra:
        marcas |= leer(extra)

    return (
        pl.DataFrame({"bloque": list(marcas), "ts": list(marcas.values())}, schema=ESQUEMA)
        .unique(subset="bloque")
        .sort("bloque")
    )


def bloque_a_ts(tabla: pl.DataFrame, bloques: Iterable[int]) -> npt.NDArray[np.int64]:
    """Marca de tiempo Unix (segundos) de cada bloque, interpolando linealmente en la tabla."""
    x = tabla["bloque"].to_numpy()
    y = tabla["ts"].to_numpy()
    consulta = np.fromiter(bloques, dtype=np.int64)
    if consulta.size and (consulta.min() < x[0] or consulta.max() > x[-1]):
        raise ValueError(f"Hay bloques fuera de la tabla ({x[0]} a {x[-1]})")
    interpolado: npt.NDArray[np.float64] = np.interp(consulta, x, y)
    return np.rint(interpolado).astype(np.int64)


def guardar(tabla: pl.DataFrame, ruta: Path) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tabla.write_parquet(ruta)


def cargar(ruta: Path) -> pl.DataFrame:
    return pl.read_parquet(ruta)
