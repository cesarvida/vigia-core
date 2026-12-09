"""Descarga masiva y reanudable de eventos a Parquet, con HyperSync.

Pensada para millones de eventos (todo el histórico de Morpho Blue o de Aave V3):
- Cada petición ``get_arrow`` trae una página (unos 12.000 eventos con ``max_num_logs=20.000``)
  en tablas Arrow, sin crear objetos de Python.
- Las páginas se acumulan y se escriben en archivos de ``filas_por_archivo`` eventos.
- Tras cada archivo se guarda ``progreso.json`` con el siguiente bloque. Si el proceso se corta,
  al relanzarlo continúa desde ahí: lo que estaba en memoria se vuelve a pedir y no se duplica.
- Los archivos se escriben con nombre temporal y se renombran al final: nunca queda uno a medias.
- Si el corte ocurre tras escribir un archivo y antes de anotarlo, al relanzar se anota.
- Nunca se borra un archivo terminado. Si algo no cuadra (falta ``progreso.json``, hay un hueco o se
  piden eventos que antes no se pedían), da error y decide una persona.

Cada fila es un log tal como está en la cadena, más la hora de su bloque.
"""

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

import hypersync
import pyarrow as pa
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


def consulta(filtro: Filtro, desde: int, hasta: int | None, max_logs: int) -> hypersync.Query:
    """Petición de una página de eventos, de ``desde`` a ``hasta`` (incluido) o hasta el último."""
    return hypersync.Query(
        from_block=desde,
        to_block=None if hasta is None else hasta + 1,  # en HyperSync no se incluye
        logs=[
            hypersync.LogSelection(address=list(contratos), topics=[list(topics0)])
            for contratos, topics0 in filtro.items()
        ],
        field_selection=_CAMPOS,
        max_num_logs=max_logs,
    )


def normalizar(logs: pa.Table | None, bloques: pa.Table | None) -> pa.Table:
    """Página de HyperSync → tabla con ``ESQUEMA`` y la hora de cada evento.

    Si en la página no hay ningún evento, HyperSync da None en lugar de las tablas.
    """
    if logs is None or bloques is None or logs.num_rows == 0:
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


class Progreso:
    """Estado de la descarga, en ``progreso.json``.

    Guarda el siguiente bloque, el recuento de filas y qué eventos se piden a cada contrato.
    """

    def __init__(self, carpeta: Path, inicio: int, filtro: Filtro) -> None:
        self.ruta = carpeta / "progreso.json"
        archivos = sorted(carpeta.glob("eventos_*.parquet"))
        datos: dict[str, Any] = {}
        if self.ruta.exists():
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        elif archivos:
            raise RuntimeError(
                f"En {carpeta} hay eventos descargados pero falta progreso.json. Recupéralo o, si "
                "quieres descargarlo todo otra vez, borra la carpeta"
            )
        self.siguiente: int = datos.get("siguiente_bloque", inicio)
        self.filas: int = datos.get("filas", 0)
        self.filtro = {c.lower(): sorted(t) for contratos, t in filtro.items() for c in contratos}
        # Los progreso.json antiguos no guardaban el filtro: se da por bueno el actual.
        self._comprobar_filtro(datos.get("filtro", self.filtro))
        self._anotar_archivos(archivos)

    def _comprobar_filtro(self, anterior: Mapping[str, Sequence[str]]) -> None:
        """Pedir un evento nuevo a un contrato ya descargado dejaría un hueco en su historia.

        Un contrato nuevo sí vale: solo aparece en la lista si se creó después de lo descargado.
        """
        for contrato, topics0 in self.filtro.items():
            nuevos = set(topics0) - set(anterior.get(contrato, topics0))
            if nuevos:
                raise RuntimeError(
                    f"De {contrato} se piden eventos que no están en lo ya descargado "
                    f"({', '.join(sorted(nuevos))}). Descárgalos en otra carpeta"
                )

    def _anotar_archivos(self, archivos: Sequence[Path]) -> None:
        """Anota los archivos que se escribieron justo antes de un corte."""
        for archivo in archivos:
            desde, hasta = rango(archivo)
            if desde < self.siguiente:
                continue  # ya estaba anotado
            if desde > self.siguiente:
                raise RuntimeError(f"Faltan los bloques {self.siguiente:,} a {desde - 1:,}")
            self.siguiente = hasta + 1
            self.filas += pq.read_metadata(archivo).num_rows

    def guardar(self) -> None:
        datos = {"siguiente_bloque": self.siguiente, "filas": self.filas, "filtro": self.filtro}
        contenido = json.dumps(datos, indent=1)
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
    progreso = Progreso(carpeta, desde, filtro)
    progreso.guardar()
    for a_medias in carpeta.glob("*.tmp"):
        a_medias.unlink()
    fin = hasta + 1
    if fin <= progreso.siguiente:  # ya está descargado: el progreso nunca retrocede
        return progreso.filas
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
        resp = await cliente.get_arrow(consulta(filtro, bloque, hasta, max_logs))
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


def contar(archivos: Iterable[Path]) -> Counter[tuple[bytes, bytes]]:
    """Cuántos eventos hay en esos archivos de cada (contrato, topic0)."""
    cuenta: Counter[tuple[bytes, bytes]] = Counter()
    for ruta in archivos:
        tabla = pq.read_table(ruta, columns=["direccion", "topic0"])
        grupos = tabla.group_by(["direccion", "topic0"]).aggregate([([], "count_all")])
        for fila in grupos.to_pylist():
            cuenta[fila["direccion"], fila["topic0"]] += fila["count_all"]
    return cuenta


def rango(archivo: Path) -> tuple[int, int]:
    """Primer y último bloque que cubre un archivo, según su nombre."""
    desde, hasta = map(int, archivo.stem.split("_")[1:])
    return desde, hasta
