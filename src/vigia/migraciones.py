"""Migraciones: cambiar el esquema de la base de datos sin perder lo que hay dentro.

En ``db/`` hay dos clases de archivos SQL:
- ``migrations/NNNN_nombre.sql``: cambios en las tablas. Cada uno se aplica una sola vez y por
  orden. Una vez publicado no se edita: para corregir algo se añade otro.
- ``views/NN_nombre.sql``: vistas y funciones. No guardan datos, así que se borran y se crean de
  nuevo cada vez que cambia algo.

La tabla ``schema_migrations`` apunta lo que ya se ha aplicado, con su huella (SHA-256). Todo lo
pendiente va en una sola transacción: si algo falla, la base de datos se queda como estaba.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from psycopg import sql

from vigia.bd import Conexion
from vigia.indexer import directo

CARPETA = Path(__file__).resolve().parents[2] / "db"

ESQUEMAS_CON_VISTAS = ["morpho", "aave"]
"""Esquemas cuyas vistas salen de ``views/``: son las que se borran y se vuelven a crear."""

_CERROJO = 8453_0001  # número cualquiera: evita que dos procesos migren a la vez

ESPERA_TABLAS = "30s"
"""Lo que se espera a que otro suelte cada tabla o vista. Mientras, la ingesta está parada."""

_CREAR_TABLA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())
"""

_ANOTAR = """
INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)
ON CONFLICT (name) DO UPDATE SET checksum = EXCLUDED.checksum, applied_at = now()
"""


@dataclass(frozen=True)
class Archivo:
    nombre: str  # con su carpeta: migrations/0001_esquema_inicial.sql
    sql: str

    @property
    def huella(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def leer(carpeta: Path) -> list[Archivo]:
    """Los SQL de una carpeta, por orden de nombre. Los saltos de línea salen siempre como \\n."""
    return [
        Archivo(f"{carpeta.name}/{r.name}", r.read_text(encoding="utf-8"))
        for r in sorted(carpeta.glob("*.sql"))
    ]


def _leer_migraciones(carpeta: Path) -> list[Archivo]:
    archivos = leer(carpeta)
    for i, archivo in enumerate(archivos, 1):
        if not re.fullmatch(rf"{carpeta.name}/{i:04d}_\w+\.sql", archivo.nombre):
            raise ValueError(f"Se esperaba la migración {i:04d} y está {archivo.nombre}")
    return archivos


def _borrar_vistas(con: Conexion) -> None:
    filas = con.execute(
        "SELECT schemaname, viewname FROM pg_views WHERE schemaname = ANY(%s)",
        (ESQUEMAS_CON_VISTAS,),
    ).fetchall()
    for esquema, vista in filas:
        nombre = sql.Identifier(esquema, vista)
        # Al borrar una vista caen las que dependen de ella: por eso IF EXISTS y CASCADE.
        con.execute(sql.SQL("DROP VIEW IF EXISTS {} CASCADE").format(nombre))


def migrar(con: Conexion, carpeta: Path = CARPETA, adoptar: int = 0) -> list[str]:
    """Aplica lo que falte. Devuelve los nombres de los archivos aplicados.

    ``adoptar`` es para bases de datos anteriores a las migraciones: da por aplicadas, sin
    ejecutarlas, las ``adoptar`` primeras.

    Si la ingesta está en marcha, espera a que acabe su vuelta: las vistas se borran y se crean de
    nuevo, y quitárselas a mitad la haría fallar. A quien solo esté leyendo una vista, como un
    informe de calidad, lo espera ``ESPERA_TABLAS``: después falla sin cambiar nada, para no tener
    parada la ingesta, y basta con repetirlo más tarde.
    """
    migraciones = _leer_migraciones(carpeta / "migrations")
    vistas = leer(carpeta / "views")
    with con.transaction():
        for cerrojo in (_CERROJO, directo.CERROJO):
            con.execute("SELECT pg_advisory_xact_lock(%s)", (cerrojo,))
        con.execute("SELECT set_config('lock_timeout', %s, true)", (ESPERA_TABLAS,))
        con.execute(_CREAR_TABLA)
        filas = con.execute("SELECT name, checksum FROM schema_migrations").fetchall()
        aplicado: dict[str, str] = dict(filas)
        if not aplicado:
            antigua = con.execute("SELECT to_regclass('public.events_raw')").fetchone() != (None,)
            if antigua and not adoptar:
                raise RuntimeError("La base de datos es anterior a las migraciones: usa --adoptar")
            for m in migraciones[:adoptar]:
                con.execute(_ANOTAR, (m.nombre, m.huella))
                aplicado[m.nombre] = m.huella
        elif adoptar:
            raise RuntimeError("Esta base de datos ya usa migraciones: no hay nada que adoptar")

        for m in migraciones:
            if aplicado.get(m.nombre, m.huella) != m.huella:
                raise RuntimeError(f"{m.nombre} ha cambiado después de aplicarse: añade otra")
        conocidas = {m.nombre for m in migraciones}
        for nombre in aplicado:
            if nombre.startswith("migrations/") and nombre not in conocidas:
                raise RuntimeError(f"Este código no conoce {nombre}: actualízalo con git pull")
        pendientes = [m for m in migraciones if m.nombre not in aplicado]
        if not pendientes and all(aplicado.get(v.nombre) == v.huella for v in vistas):
            return []

        _borrar_vistas(con)
        for archivo in (*pendientes, *vistas):
            con.execute(archivo.sql.encode())
            con.execute(_ANOTAR, (archivo.nombre, archivo.huella))
        # Vistas que ya no existen en la carpeta
        con.execute(
            "DELETE FROM schema_migrations WHERE name LIKE 'views/%%' AND name <> ALL(%s)",
            ([v.nombre for v in vistas],),
        )
    return [a.nombre for a in (*pendientes, *vistas)]
