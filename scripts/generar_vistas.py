"""Genera los SQL de las vistas que decodifican eventos (db/views/) a partir del ABI oficial.

Uso (desde la raíz de vigia-core):
    uv run python scripts/generar_vistas.py

Para aplicarlas a la base de datos: scripts/migrar.py.
"""

from vigia import migraciones
from vigia.indexer import aave, morpho


def main() -> None:
    archivos = {"01_morpho.sql": morpho.sql_vistas(), "02_aave.sql": aave.sql_vistas()}
    for nombre, sql in archivos.items():
        ruta = migraciones.CARPETA / "views" / nombre
        ruta.write_text(sql, encoding="utf-8", newline="\n")
        print(f"Escrito {ruta}")


if __name__ == "__main__":
    main()
