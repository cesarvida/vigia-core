"""Descarga masiva y reanudable de eventos a Parquet, con HyperSync.

Pensada para millones de eventos (todo el histórico de Morpho Blue o de Aave V3):
- Cada petición ``get_arrow`` trae una página (unos 12.000 eventos con ``max_num_logs=20.000``)
  en tablas Arrow, sin crear objetos de Python.
- Las páginas se acumulan y se escriben en archivos de ``filas_por_archivo`` eventos.
- Tras cada archivo se guarda ``progreso.json`` con el siguiente bloque. Si el proceso se corta,
  al relanzarlo continúa desde ahí: lo que estaba en memoria se vuelve a pedir y no se duplica.
- Los archivos se escriben con nombre temporal y se renombran al final: nunca queda uno a medias.
- Si el corte ocurre tras escribir un archivo y antes de anotarlo, al relanzar se borra y se repite.

Cada fila es un log tal como está en la cadena, más la hora de su bloque.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

import hypersync
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ESQUEMA = pa.schema(
    [
        ("bloque", pa.int64()),
        ("ts", pa.int64()),
        ("log_index", pa.int32()),
        ("tx_hash", pa.binary()),
        ("direccion", pa.binary()),
        ("topic0", pa.binary()),
        ("topic1", pa.binary()),
        ("topic2", pa.binary()),
        ("topic3", pa.binary()),
        ("data", pa.binary()),
    ]
)

_CAMPOS = hypersync.FieldSelection(
    log=[
        hypersync.LogField.ADDRESS,
        hypersync.LogField.BLOCK_NUMBER,
        hypersync.LogField.LOG_INDEX,
        hypersync.LogField.TRANSACTION_HASH,
        hypersync.LogField.TOPIC0,
        hypersync.LogField.TOPIC1,
        hypersync.LogField.TOPIC2,
        hypersync.LogField.TOPIC3,
        hypersync.LogField.DATA,
    ],
    block=[hypersync.BlockField.NUMBER, hypersync.BlockField.TIMESTAMP],
)


Filtro = Mapping[tuple[str, ...], Sequence[str]]
"""Contratos → topic0 que interesan de ellos. Un evento entra si cumple alguna de las parejas."""


class ClienteArrow(Protocol):
    async def get_arrow(self, query: hypersync.Query) -> Any: ...


def normalizar(logs: pa.Table, bloques: pa.Table) -> pa.Table:
    """Página de HyperSync → tabla con ``ESQUEMA`` y la hora de cada evento."""
    if logs.num_rows == 0:
        return ESQUEMA.empty_table()
    horas = {
        n: int.from_bytes(t, "big")
        for n, t in zip(
            bloques["number"].to_pylist(), bloques["timestamp"].to_pylist(), strict=True
        )
    }
    numeros = logs["block_number"].to_pylist()
    try:
        ts = [horas[n] for n in numeros]
    except KeyError as e:
        raise RuntimeError(f"HyperSync no devolvió la hora del bloque {e}") from None
    columnas = {
        "bloque": pa.array(numeros, pa.int64()),
        "ts": pa.array(ts, pa.int64()),
        "log_index": logs["log_index"].cast(pa.int32()),
        "tx_hash": logs["transaction_hash"],
        "direccion": logs["address"],
        "topic0": logs["topic0"],
        "topic1": logs["topic1"],
        "topic2": logs["topic2"],
        "topic3": logs["topic3"],
        "data": logs["data"],
    }
    return pa.table(columnas, schema=ESQUEMA)


def _escribir_atomico(ruta: Path, escribir: Callable[[Path], object]) -> None:
    temporal = ruta.with_name(ruta.name + ".tmp")
    escribir(temporal)
    temporal.replace(ruta)


def _limpiar_restos(carpeta: Path, siguiente: int) -> None:
    """Borra lo que dejó una ejecución interrumpida.

    - Archivos temporales a medio escribir.
    - Archivos escritos pero no anotados en el progreso (corte entre ambas cosas): empiezan en
      ``siguiente`` o más allá, y ese tramo se va a volver a descargar. Sin esto, se duplicarían.
    """
    for resto in carpeta.glob("*.tmp"):
        resto.unlink()
    for archivo in carpeta.glob("eventos_*.parquet"):
        if int(archivo.name.split("_")[1]) >= siguiente:
            archivo.unlink()


class Progreso:
    """Estado de la descarga en ``progreso.json``: siguiente bloque y recuento de filas."""

    def __init__(self, carpeta: Path, inicio: int) -> None:
        self.ruta = carpeta / "progreso.json"
        datos = json.loads(self.ruta.read_text(encoding="utf-8")) if self.ruta.exists() else {}
        self.siguiente: int = datos.get("siguiente_bloque", inicio)
        self.filas: int = datos.get("filas", 0)

    def guardar(self) -> None:
        contenido = json.dumps({"siguiente_bloque": self.siguiente, "filas": self.filas}, indent=1)
        _escribir_atomico(self.ruta, lambda r: r.write_text(contenido, encoding="utf-8"))


async def descargar_a_parquet(
    cliente: ClienteArrow,
    filtro: Filtro,
    desde: int,
    hasta: int,
    carpeta: Path,
    max_logs: int = 20_000,
    filas_por_archivo: int = 250_000,
    al_avanzar: Callable[[int, int], None] | None = None,
) -> int:
    """Descarga los logs que cumplen ``filtro`` entre ``desde`` y ``hasta`` (ambos incluidos).

    Devuelve el número total de filas guardadas en ``carpeta`` (contando descargas anteriores).
    ``al_avanzar(siguiente_bloque, filas)`` se llama después de cada página.
    """
    carpeta.mkdir(parents=True, exist_ok=True)
    progreso = Progreso(carpeta, desde)
    _limpiar_restos(carpeta, progreso.siguiente)
    fin = hasta + 1  # to_block es exclusivo en HyperSync
    if fin <= progreso.siguiente:  # ya está descargado: el progreso nunca retrocede
        return progreso.filas
    selecciones = [
        hypersync.LogSelection(address=list(contratos), topics=[list(topics0)])
        for contratos, topics0 in filtro.items()
    ]

    buffer: list[pa.Table] = []
    en_memoria = 0
    bloque = progreso.siguiente
    inicio_archivo = bloque

    def volcar(hasta_bloque: int) -> None:
        """Escribe el buffer y guarda el progreso: todo lo anterior a ``hasta_bloque`` está."""
        nonlocal buffer, en_memoria, inicio_archivo
        if en_memoria:
            tabla = pa.concat_tables(buffer).sort_by(
                [("bloque", "ascending"), ("log_index", "ascending")]
            )
            ruta = carpeta / f"eventos_{inicio_archivo:010d}_{hasta_bloque - 1:010d}.parquet"
            _escribir_atomico(ruta, lambda r: pq.write_table(tabla, r, compression="zstd"))
        progreso.filas += en_memoria
        progreso.siguiente = hasta_bloque
        progreso.guardar()
        buffer, en_memoria, inicio_archivo = [], 0, hasta_bloque

    while bloque < fin:
        consulta = hypersync.Query(
            from_block=bloque,
            to_block=fin,
            logs=selecciones,
            field_selection=_CAMPOS,
            max_num_logs=max_logs,
        )
        resp = await cliente.get_arrow(consulta)
        if resp.next_block <= bloque:
            raise RuntimeError(f"HyperSync no avanzó desde el bloque {bloque}")
        pagina = normalizar(resp.data.logs, resp.data.blocks)
        if pagina.num_rows:
            buffer.append(pagina)
            en_memoria += pagina.num_rows
        bloque = resp.next_block
        if al_avanzar:
            al_avanzar(min(bloque, fin), progreso.filas + en_memoria)
        if en_memoria >= filas_por_archivo:
            volcar(min(bloque, fin))
    volcar(fin)
    return progreso.filas


def contar_por_topic0(carpeta: Path) -> dict[bytes, int]:
    """Número de eventos por topic0 en todos los archivos descargados."""
    cuenta: dict[bytes, int] = {}
    for ruta in sorted(carpeta.glob("eventos_*.parquet")):
        vc = pc.value_counts(pq.read_table(ruta, columns=["topic0"])["topic0"])
        for fila in vc.to_pylist():
            cuenta[fila["values"]] = cuenta.get(fila["values"], 0) + fila["counts"]
    return cuenta
