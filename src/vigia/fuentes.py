"""Los servicios de los que lee Vigía, ya configurados con sus claves."""

from typing import Any

import hypersync

from vigia import config, rpc


def nodo() -> rpc.LlamarLote:
    """Nodo de Base: Alchemy y, si no contesta, uno público."""
    return rpc.cliente_rpc(config.nodos())


def cliente_hypersync() -> Any:
    """Envio HyperSync, para descargar eventos."""
    return hypersync.HypersyncClient(
        hypersync.ClientConfig(
            url=config.HYPERSYNC,
            api_token=config.variable("ENVIO_API_TOKEN"),
            # Con 30 s y 12 reintentos (por defecto), un rato de Internet lento corta la descarga.
            http_req_timeout_millis=180_000,
            max_num_retries=50,
        )
    )
