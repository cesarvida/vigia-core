"""Configuración común: variables de entorno y servicios que usa Vigía.

Las claves viven en ``.env``, que no se sube al repositorio, y llegan al programa como variables de
entorno: ``uv run --env-file .env python scripts/...``.
"""

import logging
import os

BASE = 8453
"""Identificador de la red Base (*chain id*). Cada fila de la base de datos dice de qué red es."""

HYPERSYNC = "https://base.hypersync.xyz"
RPC_RESPALDO = "https://base-rpc.publicnode.com"
"""Nodo público y sin clave, por si falla Alchemy. Solo guarda el estado de los últimos bloques."""
NODOS_DE_EVENTOS = (RPC_RESPALDO, "https://base.gateway.tenderly.co")
"""De dónde se leen los eventos nuevos, por orden. Son públicos y sin clave. Alchemy no vale: su
plan gratuito solo deja pedir 10 bloques de eventos de una vez."""
NODOS_HISTORICOS = ("https://mainnet.base.org", "https://base.drpc.org")
"""Públicos y sin clave, y guardan el estado de cualquier bloque pasado. El primero admite 25
lecturas por segundo. El segundo es para apuros: solo lotes de 3, y se cansa pronto."""


def variable(nombre: str) -> str:
    """Valor de una variable de entorno obligatoria. Si falta, el programa termina."""
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        raise SystemExit(f"Falta {nombre} en .env")
    return valor


def nodos() -> list[str]:
    """Nodos de Base a los que preguntar, por orden de preferencia. Llevan la clave en la URL."""
    return [f"https://base-mainnet.g.alchemy.com/v2/{variable('ALCHEMY_API_KEY')}", RPC_RESPALDO]


def iniciar_log() -> None:
    """Mensajes de los programas que tardan o no se paran nunca: con fecha, hora e importancia."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # httpx apunta la URL de cada petición, y la de Alchemy lleva la clave.
    for biblioteca in ("httpx", "httpcore"):
        logging.getLogger(biblioteca).setLevel(logging.WARNING)
