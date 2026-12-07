"""Descarga todo el histórico de eventos de Morpho Blue en Base a data/morpho_eventos/ (Parquet).

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/descargar_morpho.py [hasta]

Es reanudable: si se interrumpe, al relanzarlo sigue donde iba. Relanzarlo días después solo
descarga lo nuevo. Se detiene 3.000 bloques (≈ 10 min) antes del último, por si la cadena se
reorganiza. Con el plan gratuito de HyperSync (15 peticiones por minuto), la primera vez tarda
algo más de 3 horas (190 min para 25,8 millones de eventos y 0,94 GB, en diciembre de 2026).
"""

import asyncio
import os
import sys
import time
from pathlib import Path

import hypersync

from vigia.indexer import masiva, morpho

CARPETA = Path("data/morpho_eventos")
MARGEN_REORG = 3_000


async def main() -> None:
    token = os.environ.get("ENVIO_API_TOKEN", "").strip()
    if not token:
        sys.exit("Falta ENVIO_API_TOKEN en .env")
    cliente = hypersync.HypersyncClient(
        hypersync.ClientConfig(url="https://base.hypersync.xyz", api_token=token)
    )
    altura = await cliente.get_height()
    hasta = int(sys.argv[1]) if len(sys.argv) > 1 else altura - MARGEN_REORG
    topics0 = [morpho.ABI[n].topic0 for n in morpho.EVENTOS_POSICIONES]
    inicio = time.monotonic()
    ultimo_aviso = 0.0

    def avanzar(bloque: int, filas: int) -> None:
        nonlocal ultimo_aviso
        ahora = time.monotonic()
        if ahora - ultimo_aviso < 60 and bloque <= hasta:
            return
        ultimo_aviso = ahora
        minutos = (ahora - inicio) / 60
        print(
            f"{time.strftime('%H:%M:%S')}  bloque {bloque:>11,} de {hasta:,} "
            f"({bloque / hasta:6.1%})  eventos {filas:>11,}  {minutos:5.1f} min",
            flush=True,
        )

    print(f"Descargando Morpho Blue hasta el bloque {hasta:,} en {CARPETA}", flush=True)
    total = await masiva.descargar_a_parquet(
        cliente, morpho.DIRECCION, topics0, 0, hasta, CARPETA, al_avanzar=avanzar
    )

    nombres = {bytes.fromhex(morpho.ABI[n].topic0[2:]): n for n in morpho.EVENTOS_POSICIONES}
    print(f"\nTerminado: {total:,} eventos en {(time.monotonic() - inicio) / 60:.1f} min")
    tamano = sum(f.stat().st_size for f in CARPETA.glob("*.parquet")) / 1e9
    print(f"Disco: {tamano:.2f} GB en {len(list(CARPETA.glob('*.parquet')))} archivos")
    for topic0, n in sorted(masiva.contar_por_topic0(CARPETA).items(), key=lambda kv: -kv[1]):
        print(f"  {nombres.get(topic0, topic0.hex()):<20} {n:>12,}")


if __name__ == "__main__":
    asyncio.run(main())
