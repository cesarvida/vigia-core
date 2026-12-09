"""Genera los SQL de las vistas que decodifican eventos (db/views/) a partir del ABI oficial.

Uso (desde la raíz de vigia-core):
    uv run python scripts/generar_vistas.py

Para aplicarlas a la base de datos: scripts/migrar.py.
"""

from vigia import migraciones
from vigia.indexer.protocolos import PROTOCOLOS


def main() -> None:
    for i, protocolo in enumerate(PROTOCOLOS.values(), 1):
        ruta = migraciones.CARPETA / f"views/{i:02d}_{protocolo.nombre}.sql"
        ruta.write_text(protocolo.sql_vistas(), encoding="utf-8", newline="\n")
        print(f"Escrito {ruta}")


if __name__ == "__main__":
    main()
