"""Crea los usuarios de la base de datos que solo pueden leer, o les cambia la contraseña.

Uso (desde la raíz de vigia-core): uv run --env-file .env python scripts/usuarios.py

Cada programa que solo lee tiene el suyo: si alguien se hace con su contraseña, no puede cambiar ni
borrar nada. Lo que pueden ver lo decide la migración 0004 (``vigia_lectura``): los datos públicos
de la cadena, no el esquema ``app``.
"""

from psycopg import sql

from vigia import bd, config

USUARIOS = {"vigia_avisos": "AVISOS_DB_PASSWORD"}
"""Usuario → variable de .env con su contraseña."""


def crear(con: bd.Conexion, usuario: str, clave: str) -> None:
    """Se puede repetir: si ya existe, solo le pone la contraseña."""
    nombre = sql.Identifier(usuario)
    if not con.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (usuario,)).fetchone():
        con.execute(sql.SQL("CREATE ROLE {}").format(nombre))
    # Va ya cifrada: si la orden falla, PostgreSQL la escribe entera en su log
    cifrada = con.pgconn.encrypt_password(clave.encode(), usuario.encode(), b"scram-sha-256")
    con.execute(
        sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(nombre, sql.Literal(cifrada.decode()))
    )
    con.execute(sql.SQL("GRANT vigia_lectura TO {}").format(nombre))


def main() -> None:
    claves = {usuario: config.variable(nombre) for usuario, nombre in USUARIOS.items()}
    with bd.conectar(config.variable("DATABASE_URL")) as con, con.transaction():
        for usuario, clave in claves.items():
            crear(con, usuario, clave)
            print(f"{usuario}: listo, solo puede leer")


if __name__ == "__main__":
    main()
