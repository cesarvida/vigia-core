"""Tests de los usuarios que solo leen. Todo dentro de una transacción que se deshace."""

from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from ayudas import guion

from vigia.bd import Conexion
from vigia.vigilante import leer


def test_el_de_los_avisos_lee_lo_que_necesita_y_nada_mas(con: Conexion, tmp_path: Path) -> None:
    usuarios = guion("usuarios")
    usuarios.crear(con, "vigia_avisos", "una clave con 'comillas'")
    usuarios.crear(con, "vigia_avisos", "otra")  # se puede repetir
    puede_entrar = con.execute(
        "SELECT rolcanlogin, rolpassword LIKE 'SCRAM-SHA-256$%' FROM pg_authid"
        " WHERE rolname = 'vigia_avisos'"
    ).fetchone()
    assert puede_entrar == (True, True)
    con.execute("SET LOCAL ROLE vigia_avisos")
    ahora = datetime.now(UTC)
    assert leer(con, tmp_path, ahora, ahora).medidas
    for prohibido in ("DELETE FROM progress", "CREATE TABLE x ()", "SELECT * FROM app.users"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), con.transaction():
            con.execute(prohibido)
