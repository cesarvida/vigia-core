"""Base de datos de pruebas, común a todos los tests.

Los tests no tocan nunca los datos reales: al empezar se crea otra base de datos, con el mismo
nombre terminado en ``_test``, y se le aplican las migraciones. Para usarla:

    docker compose up -d --wait
    uv run --env-file .env pytest -q

Sin DATABASE_URL, los tests que la necesitan se saltan.
"""

import os
from collections.abc import Iterator

import pytest
from psycopg import conninfo, sql

from vigia import bd, migraciones


def crear_bd(final: str) -> str:
    """Crea desde cero la base de datos de pruebas con ese final y devuelve su URL."""
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        pytest.skip("sin DATABASE_URL: no hay base de datos")
    assert final.endswith("_test")  # aquí se borra: que nunca sea la de verdad
    nombre = f"{conninfo.conninfo_to_dict(url)['dbname']}{final}"
    with bd.conectar(url) as con:
        destino = sql.Identifier(nombre)
        con.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(destino))
        con.execute(sql.SQL("CREATE DATABASE {}").format(destino))
    return conninfo.make_conninfo(url, dbname=nombre)


@pytest.fixture(scope="session")
def url_bd() -> str:
    """La base de datos de pruebas, con el esquema al día y sin datos."""
    url = crear_bd("_test")
    with bd.conectar(url) as con:
        migraciones.migrar(con)
    return url


@pytest.fixture
def con(url_bd: str) -> Iterator[bd.Conexion]:
    """Conexión dentro de una transacción que se deshace al acabar el test."""
    with bd.conectar(url_bd) as c, c.transaction(force_rollback=True):
        yield c


@pytest.fixture
def con_confirmada(url_bd: str) -> Iterator[bd.Conexion]:
    """Conexión normal, para probar qué queda confirmado. Al acabar se vacían las tablas."""
    with bd.conectar(url_bd) as c:
        yield c
        tablas = c.execute(
            "SELECT schemaname, tablename FROM pg_tables WHERE tablename <> 'schema_migrations'"
            " AND schemaname IN ('public', 'morpho', 'aave', 'app')"
        ).fetchall()
        lista = sql.SQL(", ").join(sql.Identifier(*t) for t in tablas)
        c.execute(sql.SQL("TRUNCATE {} CASCADE").format(lista))


@pytest.fixture
def con_vacia() -> Iterator[bd.Conexion]:
    """Conexión a una base de datos recién creada, sin ninguna tabla."""
    with bd.conectar(crear_bd("_vacia_test")) as c:
        yield c
