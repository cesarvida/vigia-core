"""Tests de las migraciones, con carpetas de SQL inventadas y una base de datos vacía."""

from pathlib import Path

import psycopg
import pytest

from vigia import bd, migraciones
from vigia.indexer import directo


@pytest.fixture
def carpeta(tmp_path: Path) -> Path:
    for sub in ("migrations", "views"):
        (tmp_path / sub).mkdir()
    escribir(tmp_path, "migrations/0001_tabla.sql", "CREATE TABLE cosas (a int, b int);")
    escribir(
        tmp_path,
        "views/01_vistas.sql",
        "CREATE SCHEMA IF NOT EXISTS morpho;\n"
        "CREATE VIEW morpho.una AS SELECT a FROM cosas;\n"
        "CREATE VIEW morpho.otra AS SELECT a FROM morpho.una;",
    )
    return tmp_path


def escribir(carpeta: Path, nombre: str, sql: str) -> None:
    (carpeta / nombre).write_text(sql, encoding="utf-8")


def columnas(con: bd.Conexion, tabla: str) -> list[str]:
    filas = con.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attnum > 0"
        " ORDER BY attnum",
        (tabla,),
    )
    return [nombre for (nombre,) in filas]


def test_aplica_una_sola_vez(con_vacia: bd.Conexion, carpeta: Path) -> None:
    esperado = ["migrations/0001_tabla.sql", "views/01_vistas.sql"]
    assert migraciones.migrar(con_vacia, carpeta) == esperado
    assert columnas(con_vacia, "morpho.otra") == ["a"]
    assert migraciones.migrar(con_vacia, carpeta) == []


def test_una_migracion_nueva_rehace_las_vistas(con_vacia: bd.Conexion, carpeta: Path) -> None:
    """Cambiar el tipo de una columna falla si hay vistas que la usan: por eso se borran antes."""
    migraciones.migrar(con_vacia, carpeta)
    con_vacia.execute("INSERT INTO cosas VALUES (1, 2)")
    escribir(carpeta, "migrations/0002_tipo.sql", "ALTER TABLE cosas ALTER a TYPE bigint;")
    assert migraciones.migrar(con_vacia, carpeta) == [
        "migrations/0002_tipo.sql",
        "views/01_vistas.sql",
    ]
    assert con_vacia.execute("SELECT a FROM morpho.otra").fetchall() == [(1,)]


def test_espera_a_que_la_ingesta_acabe_su_vuelta(con_vacia: bd.Conexion, carpeta: Path) -> None:
    """Quitarle las vistas a mitad la haría fallar."""
    con_vacia.execute("SET lock_timeout = '200ms'")
    with bd.conectar(con_vacia.info.dsn + f" password={con_vacia.info.password}") as ingesta:
        ingesta.execute("SELECT pg_advisory_lock(%s)", (directo.CERROJO,))
        with pytest.raises(psycopg.errors.LockNotAvailable):
            migraciones.migrar(con_vacia, carpeta)
        ingesta.execute("SELECT pg_advisory_unlock(%s)", (directo.CERROJO,))
        assert migraciones.migrar(con_vacia, carpeta)
        # Y al acabar lo suelta
        assert ingesta.execute(
            "SELECT pg_try_advisory_lock(%s)", (directo.CERROJO,)
        ).fetchone() == (True,)


def test_no_tiene_parada_la_ingesta_por_una_vista_ocupada(
    con_vacia: bd.Conexion, carpeta: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si alguien la está leyendo, migrar se rinde, no cambia nada y suelta el cerrojo."""
    migraciones.migrar(con_vacia, carpeta)
    escribir(carpeta, "migrations/0002_mas.sql", "CREATE TABLE mas (x int);")
    monkeypatch.setattr(migraciones, "ESPERA_TABLAS", "200ms")
    con_vacia.execute("SET statement_timeout = '10s'")  # sin el límite, esperaría para siempre
    with bd.conectar(con_vacia.info.dsn + f" password={con_vacia.info.password}") as lector:
        with lector.transaction():
            lector.execute("SELECT * FROM morpho.otra")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                migraciones.migrar(con_vacia, carpeta)
            assert lector.execute(
                "SELECT pg_try_advisory_xact_lock(%s)", (directo.CERROJO,)
            ).fetchone() == (True,)
        assert columnas(con_vacia, "mas") == []
        assert migraciones.migrar(con_vacia, carpeta)
    # El límite es solo de la migración: la conexión se queda como estaba
    assert con_vacia.execute("SHOW lock_timeout").fetchone() == ("0",)


def test_una_vista_puede_cambiar_de_columnas_y_desaparecer(
    con_vacia: bd.Conexion, carpeta: Path
) -> None:
    migraciones.migrar(con_vacia, carpeta)
    escribir(carpeta, "views/01_vistas.sql", "CREATE VIEW morpho.una AS SELECT b, a FROM cosas;")
    assert migraciones.migrar(con_vacia, carpeta) == ["views/01_vistas.sql"]
    assert columnas(con_vacia, "morpho.una") == ["b", "a"]
    assert columnas(con_vacia, "morpho.otra") == []


def test_si_algo_falla_no_queda_nada_a_medias(con_vacia: bd.Conexion, carpeta: Path) -> None:
    migraciones.migrar(con_vacia, carpeta)
    escribir(carpeta, "migrations/0002_bien.sql", "CREATE TABLE buena (x int);")
    escribir(carpeta, "migrations/0003_mal.sql", "CREATE TABLE mala (x tipo_inventado);")
    with pytest.raises(psycopg.errors.UndefinedObject):
        migraciones.migrar(con_vacia, carpeta)
    assert columnas(con_vacia, "buena") == []
    assert columnas(con_vacia, "morpho.otra") == ["a"]  # las vistas siguen ahí


def test_no_se_puede_editar_una_migracion_ya_aplicada(
    con_vacia: bd.Conexion, carpeta: Path
) -> None:
    migraciones.migrar(con_vacia, carpeta)
    escribir(carpeta, "migrations/0001_tabla.sql", "CREATE TABLE cosas (a int, b int, c int);")
    with pytest.raises(RuntimeError, match="ha cambiado"):
        migraciones.migrar(con_vacia, carpeta)


def test_los_saltos_de_linea_de_windows_no_cuentan(con_vacia: bd.Conexion, carpeta: Path) -> None:
    (carpeta / "migrations/0001_tabla.sql").write_bytes(b"CREATE TABLE\ncosas (a int, b int);")
    migraciones.migrar(con_vacia, carpeta)
    (carpeta / "migrations/0001_tabla.sql").write_bytes(b"CREATE TABLE\r\ncosas (a int, b int);")
    assert migraciones.migrar(con_vacia, carpeta) == []


def test_codigo_antiguo_con_una_base_de_datos_nueva(con_vacia: bd.Conexion, carpeta: Path) -> None:
    escribir(carpeta, "migrations/0002_mas.sql", "CREATE TABLE mas (x int);")
    migraciones.migrar(con_vacia, carpeta)
    (carpeta / "migrations/0002_mas.sql").unlink()
    with pytest.raises(RuntimeError, match="no conoce"):
        migraciones.migrar(con_vacia, carpeta)


@pytest.mark.parametrize("nombre", ["0003_salto.sql", "0001_repetida.sql", "0002-guion.sql"])
def test_la_numeracion_tiene_que_ser_seguida(
    con_vacia: bd.Conexion, carpeta: Path, nombre: str
) -> None:
    escribir(carpeta, f"migrations/{nombre}", "SELECT 1;")
    with pytest.raises(ValueError, match="Se esperaba"):
        migraciones.migrar(con_vacia, carpeta)


def test_adoptar_una_base_de_datos_anterior(con_vacia: bd.Conexion, carpeta: Path) -> None:
    con_vacia.execute("CREATE TABLE events_raw (x int); CREATE TABLE cosas (a int, b int)")
    with pytest.raises(RuntimeError, match="adoptar"):
        migraciones.migrar(con_vacia, carpeta)
    escribir(carpeta, "migrations/0002_mas.sql", "CREATE TABLE mas (x int);")
    aplicado = migraciones.migrar(con_vacia, carpeta, adoptar=1)
    assert aplicado == ["migrations/0002_mas.sql", "views/01_vistas.sql"]
    with pytest.raises(RuntimeError, match="nada que adoptar"):
        migraciones.migrar(con_vacia, carpeta, adoptar=1)


# --------------------------------------------------------------------- las migraciones de verdad


def test_el_esquema_real_esta_al_dia(con: bd.Conexion) -> None:
    assert migraciones.migrar(con) == []


def test_el_rol_de_lectura_ve_la_blockchain_pero_no_los_datos_personales(con: bd.Conexion) -> None:
    con.execute("SET LOCAL ROLE vigia_lectura")
    for tabla in ("events_raw", "markets", "positions_snapshot", "morpho.borrow", "aave.reserves"):
        con.execute(f"SELECT 1 FROM {tabla}".encode())
    escribir_datos = "INSERT INTO ingest_files VALUES ('a', 'b', 1, 1)"
    for prohibido in ("SELECT 1 FROM app.users", escribir_datos):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), con.transaction():
            con.execute(prohibido.encode())
