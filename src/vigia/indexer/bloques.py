"""Conversión de número de bloque a marca de tiempo en Base.

Base no tiene un tiempo de bloque fijo a lo largo de su historia (pasó de 2 s a 0,2 s en
noviembre de 2026), así que nunca se convierte con una constante: se guarda una tabla de
marcas de tiempo reales y se interpola linealmente entre ellas.

La tabla se construye con un muestreo adaptativo:
1. Se lee la marca de tiempo de un bloque de cada ``paso`` (por defecto, 10.000).
2. En los tramos donde el ritmo de bloques cambia respecto al tramo vecino, se vuelve a
   muestrear con ``paso_fino`` (por defecto, 100) para localizar el cambio con precisión.
"""

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

import numpy as np
import numpy.typing as npt
import polars as pl

from vigia.rpc import LlamarLote

LectorMarcas = Callable[[Sequence[int]], dict[int, int]]
"""Recibe números de bloque y devuelve {bloque: marca de tiempo Unix en segundos}."""

ESQUEMA = {"bloque": pl.Int64, "ts": pl.Int64}


def lector_rpc(llamar: LlamarLote) -> LectorMarcas:
    """Lector de marcas de tiempo con ``eth_getBlockByNumber`` en lotes JSON-RPC."""

    def leer(bloques: Sequence[int]) -> dict[int, int]:
        respuestas = llamar([("eth_getBlockByNumber", [hex(b), False]) for b in bloques])
        marcas: dict[int, int] = {}
        for b, res in zip(bloques, respuestas, strict=True):
            if res.get("error") or res.get("result") is None:
                raise RuntimeError(f"El RPC no devolvió el bloque {b}: {res.get('error')}")
            marcas[b] = int(res["result"]["timestamp"], 16)
        return marcas

    return leer


def ultimo_definitivo(llamar: LlamarLote) -> tuple[int, int]:
    """(número, marca de tiempo) del último bloque definitivo: el que ya no puede cambiar."""
    [respuesta] = llamar([("eth_getBlockByNumber", ["finalized", False])])
    bloque = respuesta.get("result")
    if not bloque:
        raise RuntimeError(f"El RPC no devolvió el bloque definitivo: {respuesta.get('error')}")
    return int(bloque["number"], 16), int(bloque["timestamp"], 16)


def primer_bloque_desde(leer: LectorMarcas, momento: int, ultimo: int) -> int:
    """El primer bloque con hora Unix ``momento`` o posterior, por bisección hasta ``ultimo``."""
    hora_ultimo = leer([ultimo])[ultimo]
    if hora_ultimo < momento:
        raise ValueError(f"El bloque {ultimo:,} es anterior al momento buscado")
    # No ha habido nunca más de 10 bloques por segundo: no hace falta buscar más atrás
    bajo, alto = max(ultimo - (hora_ultimo - momento) * 10 - 10, 0), ultimo
    while bajo < alto:
        medio = (bajo + alto) // 2
        if leer([medio])[medio] < momento:
            bajo = medio + 1
        else:
            alto = medio
    return bajo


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
