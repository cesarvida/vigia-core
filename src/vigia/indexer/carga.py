"""Carga en PostgreSQL (tabla ``events_raw``) de los Parquet que descarga ``masiva``.

Cada archivo se carga en una sola transacción, todo o nada:
1. ``COPY`` de las filas a una tabla temporal (mucho más rápido que un INSERT por fila).
2. ``INSERT ... ON CONFLICT DO NOTHING`` a ``events_raw``: un evento que ya estaba se ignora.
3. Se anota el archivo en ``ingest_files``, para saltarlo la próxima vez.

Los datos y la anotación se confirman a la vez. Si el proceso se corta, PostgreSQL deshace el
archivo a medias y al relanzar se repite entero: ni se pierde ni se duplica.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psycopg
import pyarrow.parquet as pq

Conexion = psycopg.Connection[tuple[Any, ...]]

# Columna del Parquet → tipo en PostgreSQL. COPY binario no convierte tipos: hay que decirlos.
_COLUMNAS = {
    "bloque": "int8",
    "ts": "int8",
    "log_index": "int4",
    "tx_hash": "bytea",
    "direccion": "bytea",
    "topic0": "bytea",
    "topic1": "bytea",
    "topic2": "bytea",
    "topic3": "bytea",
    "data": "bytea",
}

_CREAR_TEMPORAL = """
CREATE TEMP TABLE carga (
  block int8, ts int8, log_index int4, tx_hash bytea, address bytea,
  topic0 bytea, topic1 bytea, topic2 bytea, topic3 bytea, data bytea
) ON COMMIT DROP
"""

_COPIAR = """
COPY carga (block, ts, log_index, tx_hash, address, topic0, topic1, topic2, topic3, data)
FROM STDIN (FORMAT BINARY)
"""

_INSERTAR = """
INSERT INTO events_raw
  (block, ts, log_index, finalized, tx_hash, address, topic0, topic1, topic2, topic3, data)
SELECT block, to_timestamp(ts), log_index, true, tx_hash, address,
       topic0, topic1, topic2, topic3, data
FROM carga
ON CONFLICT (tx_hash, log_index) DO NOTHING
"""

_ANOTAR = """
INSERT INTO ingest_files (source, file, rows, inserted) VALUES (%s, %s, %s, %s)
"""


def conectar(url: str) -> Conexion:
    """Conexión en autocommit: así cada ``con.transaction()`` es una transacción de verdad.

    Sin autocommit, psycopg abre una transacción con el primer SELECT y las siguientes serían
    solo puntos de guardado dentro de ella: nada quedaría confirmado hasta el final.
    """
    return psycopg.connect(url, autocommit=True, connect_timeout=10)


def pendientes(con: Conexion, fuente: str, carpeta: Path) -> list[Path]:
    """Archivos de ``carpeta`` que aún no se han cargado, por orden de bloque."""
    filas = con.execute("SELECT file FROM ingest_files WHERE source = %s", (fuente,))
    hechos = {archivo for (archivo,) in filas}
    return [r for r in sorted(carpeta.glob("eventos_*.parquet")) if r.name not in hechos]


def cargar_archivo(con: Conexion, fuente: str, ruta: Path) -> tuple[int, int]:
    """Carga un Parquet. Devuelve (filas del archivo, filas nuevas insertadas).

    Las filas se marcan como ``finalized``: el histórico solo contiene bloques definitivos.
    """
    tabla = pq.read_table(ruta, columns=list(_COLUMNAS))
    with con.transaction(), con.cursor() as cur:
        cur.execute(_CREAR_TEMPORAL)
        with cur.copy(_COPIAR) as copia:
            copia.set_types(list(_COLUMNAS.values()))
            for lote in tabla.to_batches(max_chunksize=10_000):
                columnas = [columna.to_pylist() for columna in lote.columns]
                for fila in zip(*columnas, strict=True):
                    copia.write_row(fila)
        cur.execute(_INSERTAR)
        insertadas = cur.rowcount
        cur.execute(_ANOTAR, (fuente, ruta.name, tabla.num_rows, insertadas))
    return tabla.num_rows, insertadas


def contar_por_topic0(con: Conexion, direcciones: Sequence[bytes]) -> dict[bytes, int]:
    """Número de eventos de unos contratos en ``events_raw``, por topic0."""
    filas = con.execute(
        "SELECT topic0, count(*) FROM events_raw WHERE address = ANY(%s) GROUP BY topic0",
        (list(direcciones),),
    )
    return {bytes(topic0): n for topic0, n in filas}
