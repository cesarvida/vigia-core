"""Hasta qué bloque ha llegado cada proceso (tabla ``progress``)."""

from collections.abc import Sequence
from datetime import timedelta
from typing import NamedTuple

from vigia.bd import Conexion
from vigia.config import BASE

SIN_EMPEZAR = -1

REGLAS = "reglas.aave"
"""Lectura de las reglas de riesgo de Aave."""

REVISION = "mercados.morpho"
"""Revisión de qué mercados de Morpho son de fiar."""

FOTOS = "fotos.hf"
"""Las fotos del factor de salud: una por hora. Su bloque es el de la última."""

RETRASO_MAXIMO = timedelta(minutes=30)
RETRASOS_MAXIMOS = {
    REGLAS: timedelta(hours=6),
    REVISION: timedelta(days=2),
    FOTOS: timedelta(hours=2),
}
"""Cuánto puede llevar un proceso sin avanzar. Estos no se hacen en cada vuelta."""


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


def vigilar(con: Conexion, proceso: str) -> None:
    """Apunta un proceso que aún no ha avanzado, para que ``estados`` avise si no llega a hacerlo.

    Si ya estaba, no toca nada: su plazo sigue contando desde la última vez que avanzó.
    """
    con.execute(
        "INSERT INTO progress (chain_id, process, block) VALUES (%s, %s, %s)"
        " ON CONFLICT (chain_id, process) DO NOTHING",
        (BASE, proceso, SIN_EMPEZAR),
    )


class Estado(NamedTuple):
    proceso: str
    bloque: int
    retraso: timedelta  # desde la última vez que avanzó

    @property
    def parado(self) -> bool:
        return self.retraso > RETRASOS_MAXIMOS.get(self.proceso, RETRASO_MAXIMO)


def estados(con: Conexion) -> list[Estado]:
    """Cómo va cada proceso, por orden alfabético."""
    filas = con.execute(
        "SELECT process, block, now() - updated_at FROM progress WHERE chain_id = %s"
        " ORDER BY process",
        (BASE,),
    )
    return [Estado(*fila) for fila in filas]


def parados(todos: Sequence[Estado], recuperando: bool) -> list[Estado]:
    """Los que llevan parados más de lo suyo.

    Recuperando fotos perdidas, los mercados no se revisan a propósito: no cuentan.
    """
    return [e for e in todos if e.parado and not (recuperando and e.proceso == REVISION)]


def borrar(con: Conexion, proceso: str) -> None:
    con.execute("DELETE FROM progress WHERE chain_id = %s AND process = %s", (BASE, proceso))
