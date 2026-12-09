"""Configuración común: variables de entorno y servicios que usa Vigía.

Las claves viven en ``.env``, que no se sube al repositorio, y llegan al programa como variables de
entorno: ``uv run --env-file .env python scripts/...``.
"""

import os

BASE = 8453
"""Identificador de la red Base (*chain id*). Cada fila de la base de datos dice de qué red es."""


def variable(nombre: str) -> str:
    """Valor de una variable de entorno obligatoria. Si falta, el programa termina."""
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        raise SystemExit(f"Falta {nombre} en .env")
    return valor
