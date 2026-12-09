"""Hasta qué bloque ha llegado cada proceso (tabla ``progress``)."""

from vigia.bd import Conexion
from vigia.config import BASE

SIN_EMPEZAR = -1


def eventos(protocolo: str) -> str:
    """Nombre del proceso que guarda los eventos de un protocolo.

    Su bloque significa: hasta aquí están todos los eventos, y son definitivos.
    """
    return f"eventos.{protocolo}"


def leer(con: Conexion, proceso: str) -> int:
    """Último bloque completo del proceso, o ``SIN_EMPEZAR``."""
    fila = con.execute(
        "SELECT block FROM progress WHERE chain_id = %s AND process = %s", (BASE, proceso)
    ).fetchone()
    return int(fila[0]) if fila else SIN_EMPEZAR


def anotar(con: Conexion, proceso: str, bloque: int) -> None:
    con.execute(
        "INSERT INTO progress (chain_id, process, block) VALUES (%s, %s, %s)"
        " ON CONFLICT (chain_id, process) DO UPDATE SET block = EXCLUDED.block, updated_at = now()",
        (BASE, proceso, bloque),
    )


def borrar(con: Conexion, proceso: str) -> None:
    con.execute("DELETE FROM progress WHERE chain_id = %s AND process = %s", (BASE, proceso))
