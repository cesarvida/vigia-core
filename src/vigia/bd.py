"""Conexión con la base de datos (PostgreSQL + TimescaleDB)."""

from typing import Any

import psycopg

Conexion = psycopg.Connection[tuple[Any, ...]]


def conectar(url: str) -> Conexion:
    """Conexión en autocommit: así cada ``con.transaction()`` es una transacción de verdad.

    Sin autocommit, psycopg abre una transacción con el primer SELECT y las siguientes serían
    solo puntos de guardado dentro de ella: nada quedaría confirmado hasta el final.
    """
    return psycopg.connect(url, autocommit=True, connect_timeout=10)
