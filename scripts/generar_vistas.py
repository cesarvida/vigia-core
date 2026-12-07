"""Genera db/init/002_vistas_morpho.sql y, si hay base de datos, lo aplica.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/generar_vistas.py

Sin DATABASE_URL solo escribe el archivo. Una base de datos nueva ya nace con las vistas, porque
PostgreSQL ejecuta al crearse todo lo que hay en db/init/.
"""

import os
from pathlib import Path

from vigia.indexer import carga, morpho

DESTINO = Path(__file__).resolve().parents[1] / "db/init/002_vistas_morpho.sql"


def main() -> None:
    sql = morpho.sql_vistas()
    DESTINO.write_text(sql, encoding="utf-8", newline="\n")
    print(f"Escrito {DESTINO}")
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("Sin DATABASE_URL: no se aplica a ninguna base de datos")
        return
    with carga.conectar(url) as con, con.transaction():
        con.execute(sql.encode())
    print("Vistas aplicadas a la base de datos")


if __name__ == "__main__":
    main()
