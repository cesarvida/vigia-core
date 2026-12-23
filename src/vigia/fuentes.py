"""Los servicios de los que lee Vigía, ya configurados con sus claves."""

from typing import Any

import hypersync

from vigia import config, rpc
from vigia.indexer import getlogs


def nodo() -> rpc.LlamarLote:
    """Nodo de Base: Alchemy y, si no contesta, uno público."""
    return rpc.cliente_rpc(config.nodos())


def nodos_de_eventos() -> getlogs.NodosDeEventos:
    """Nodos de los que leer los eventos nuevos, sin clave."""
    # Poca espera y un solo reintento: si uno no contesta, mejor pasar pronto al otro. No se
    # recuerda que falló, y cada vuelta son varias peticiones.
    return getlogs.NodosDeEventos(
        [rpc.cliente_rpc(url, timeout=10, reintentos=1) for url in config.NODOS_DE_EVENTOS]
    )


def cliente_hypersync() -> Any:
    """Envio HyperSync, para descargar el histórico."""
    return hypersync.HypersyncClient(
        hypersync.ClientConfig(
            url=config.HYPERSYNC,
            api_token=config.variable("ENVIO_API_TOKEN"),
            # Con 30 s y 12 reintentos (por defecto), un rato de Internet lento corta la descarga.
            http_req_timeout_millis=180_000,
            max_num_retries=50,
        )
    )
