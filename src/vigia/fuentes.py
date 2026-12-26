"""Los servicios de los que lee Vigía, ya configurados con sus claves."""

from typing import Any

import hypersync

from vigia import config, rpc
from vigia.indexer import getlogs


def nodo() -> rpc.LlamarLote:
    """Nodo de Base: Alchemy y, si no contesta, uno público."""
    return rpc.cliente_rpc(config.nodos())


def nodo_con_prisa() -> rpc.LlamarLote:
    """Como ``nodo``, para lo que hace esperar a la ingesta de eventos.

    Se rinde antes y, si el principal no contesta, sigue con el que sí. Conviene pedir uno nuevo
    cada vez, para volver a probar el principal.
    """
    return rpc.cliente_rpc(config.nodos(), timeout=10, reintentos=2, recordar=True)


def nodos_de_eventos() -> getlogs.NodosDeEventos:
    """Nodos de los que leer los eventos nuevos, sin clave."""
    # Poca espera y un solo reintento: si uno no contesta, mejor pasar pronto al otro. No se
    # recuerda que falló, y cada vuelta son varias peticiones.
    return getlogs.NodosDeEventos(
        [rpc.cliente_rpc(url, timeout=10, reintentos=1) for url in config.NODOS_DE_EVENTOS]
    )


def nodos_por_separado() -> dict[str, getlogs.NodosDeEventos]:
    """Los mismos, cada uno por su lado, para comparar lo que dicen. Aquí no hay prisa."""
    return {
        url.removeprefix("https://"): getlogs.NodosDeEventos(
            [rpc.cliente_rpc(url, timeout=30, reintentos=4)]
        )
        for url in config.NODOS_DE_EVENTOS
    }


def nodo_historico() -> rpc.LlamarLote:
    """Para leer contratos en bloques de hace meses, sin gastar la cuota de Alchemy.

    Son miles de peticiones: si el principal no contesta, sigue con el otro sin volver a esperarlo.
    """
    return rpc.cliente_rpc(config.NODOS_HISTORICOS, lote=3, recordar=True)


def cliente_hypersync(reintentos: int = 50, timeout_ms: int = 180_000) -> Any:
    """Envio HyperSync, para descargar el histórico.

    Las esperas por defecto son largas: con las de la biblioteca (30 s y 12 reintentos), un rato de
    Internet lento corta la descarga.
    """
    return hypersync.HypersyncClient(
        hypersync.ClientConfig(
            url=config.HYPERSYNC,
            api_token=config.variable("ENVIO_API_TOKEN"),
            http_req_timeout_millis=timeout_ms,
            max_num_retries=reintentos,
        )
    )
