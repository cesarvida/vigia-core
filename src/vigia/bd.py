"""Conexión con la base de datos (PostgreSQL + TimescaleDB)."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

Conexion = psycopg.Connection[tuple[Any, ...]]


def conectar(url: str) -> Conexion:
    """Conexión en autocommit: así cada ``con.transaction()`` es una transacción de verdad.

    Sin autocommit, psycopg abre una transacción con el primer SELECT y las siguientes serían
    solo puntos de guardado dentro de ella: nada quedaría confirmado hasta el final.
    """
    return psycopg.connect(url, autocommit=True, connect_timeout=10)


@contextmanager
def mismo_instante(con: Conexion) -> Iterator[None]:
    """Todas las consultas de dentro ven los datos del mismo instante.

    Sin esto, entre una consulta y la siguiente otro programa podría añadir eventos, y los números
    no cuadrarían.
    """
    primera = con.info.transaction_status == TransactionStatus.IDLE
    with con.transaction():
        if primera:
            con.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        yield
