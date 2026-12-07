"""Descarga todo el histórico de eventos de Morpho Blue en Base a data/morpho_eventos/ (Parquet).

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/descargar_morpho.py [hasta]

Es reanudable: si se interrumpe, al relanzarlo sigue donde iba. Relanzarlo días después solo
descarga lo nuevo. Se detiene en el último bloque definitivo (*finalized*), que ya no puede cambiar
aunque la cadena se reorganice. Con el plan gratuito de HyperSync (15 peticiones por minuto), la
primera vez tarda algo más de 3 horas (25,8 millones de eventos y 0,94 GB en diciembre de 2026).
"""

import asyncio
import os
import sys
import time
from pathlib import Path

import hypersync

from vigia import rpc
from vigia.indexer import masiva, morpho

CARPETA = Path("data/morpho_eventos")


def ultimo_definitivo(clave_alchemy: str) -> int:
    """Número del último bloque que la red considera definitivo."""
    llamar = rpc.cliente_rpc(f"https://base-mainnet.g.alchemy.com/v2/{clave_alchemy}")
    [respuesta] = llamar([("eth_getBlockByNumber", ["finalized", False])])
    if not respuesta.get("result"):
        sys.exit(f"El RPC no devolvió el bloque definitivo: {respuesta.get('error')}")
    return int(respuesta["result"]["number"], 16)


async def main() -> None:
    token = os.environ.get("ENVIO_API_TOKEN", "").strip()
    if not token:
        sys.exit("Falta ENVIO_API_TOKEN en .env")
    clave_alchemy = os.environ.get("ALCHEMY_API_KEY", "").strip()
    if not clave_alchemy:
        sys.exit("Falta ALCHEMY_API_KEY en .env")
    cliente = hypersync.HypersyncClient(
        hypersync.ClientConfig(url="https://base.hypersync.xyz", api_token=token)
    )
    altura = await cliente.get_height()
    definitivo = min(altura, ultimo_definitivo(clave_alchemy))
    hasta = min(int(sys.argv[1]), definitivo) if len(sys.argv) > 1 else definitivo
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
