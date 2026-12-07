"""Genera los SQL de las vistas (db/init/00?_vistas_*.sql) y, si hay base de datos, los aplica.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/generar_vistas.py

Sin DATABASE_URL solo escribe los archivos. Una base de datos nueva ya nace con las vistas, porque
PostgreSQL ejecuta al crearse todo lo que hay en db/init/, por orden alfabético.
"""

import os
from pathlib import Path

from vigia.indexer import aave, carga, morpho

CARPETA = Path(__file__).resolve().parents[1] / "db/init"


def main() -> None:
    archivos = {
        "002_vistas_morpho.sql": morpho.sql_vistas(),
        "004_vistas_aave.sql": aave.sql_vistas(),
    }
    for nombre, sql in archivos.items():
        (CARPETA / nombre).write_text(sql, encoding="utf-8", newline="\n")
        print(f"Escrito {CARPETA / nombre}")
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("Sin DATABASE_URL: no se aplican a ninguna base de datos")
        return
    with carga.conectar(url) as con, con.transaction():
        for sql in archivos.values():
            con.execute(sql.encode())
    print("Vistas aplicadas a la base de datos")


if __name__ == "__main__":
    main()
