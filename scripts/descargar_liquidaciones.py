"""Descarga las liquidaciones de Morpho Blue y Aave V3 en Base y las guarda en Parquet.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/descargar_liquidaciones.py [desde] [hasta]

Por defecto cubre el periodo analizado en el plan (26-sep a 27-nov-2026). Si existe
data/bloques_tiempo.parquet, contrasta la hora de cada evento con esa tabla.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

import hypersync
import numpy as np

from vigia.indexer import bloques as B
from vigia.indexer import eventos as E
from vigia.indexer import liquidaciones as L

DESDE, HASTA = 51_810_776, 62_760_776
DATOS = Path("data")


async def main() -> None:
    desde = int(sys.argv[1]) if len(sys.argv) > 1 else DESDE
    hasta = int(sys.argv[2]) if len(sys.argv) > 2 else HASTA
    token = os.environ.get("ENVIO_API_TOKEN", "").strip()
    if not token:
        sys.exit("Falta ENVIO_API_TOKEN en .env")
    cliente = hypersync.HypersyncClient(
        hypersync.ClientConfig(url="https://base.hypersync.xyz", api_token=token)
    )
    ruta_tabla = DATOS / "bloques_tiempo.parquet"
    tabla_bloques = B.cargar(ruta_tabla) if ruta_tabla.exists() else None

    for evento in (L.MORPHO_LIQUIDATE, L.AAVE_LIQUIDATION_CALL):
        inicio = time.monotonic()

        def progreso(bloque: int, ev: E.Evento = evento) -> None:
            hecho = (min(bloque, hasta) - desde) / (hasta - desde)
            print(f"\r  {ev.protocolo}: {hecho:6.1%}", end="", flush=True)

        logs = await E.descargar(cliente, evento, desde, hasta, al_avanzar=progreso)
        tabla = L.a_tabla(evento, logs)
        ruta = DATOS / f"liq_{evento.protocolo}.parquet"
        DATOS.mkdir(exist_ok=True)
        tabla.write_parquet(ruta)

        print(f"\r{evento.protocolo.upper()} ({time.monotonic() - inicio:.0f} s) -> {ruta}")
        print(f"  eventos:          {tabla.height:,}")
        print(f"  transacciones:    {tabla['tx_hash'].n_unique():,}")
        print(f"  prestatarios:     {tabla['prestatario'].n_unique():,}")
        print(f"  liquidadores:     {tabla['liquidador'].n_unique():,}")
        if "market_id" in tabla.columns:
            print(f"  mercados:         {tabla['market_id'].n_unique():,}")
        if tabla_bloques is not None and tabla.height:
            estimado = B.bloque_a_ts(tabla_bloques, tabla["bloque"].to_list())
            dif = np.abs(estimado - tabla["ts"].to_numpy())
            print(f"  hora vs tabla:    error máx. {dif.max()} s, medio {dif.mean():.1f} s")


if __name__ == "__main__":
    asyncio.run(main())
