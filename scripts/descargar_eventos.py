"""Descarga a Parquet todo el histórico de eventos de un protocolo en Base.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/descargar_eventos.py morpho|aave [hasta]

Guarda en data/morpho_eventos/ o data/aave_eventos/. Es reanudable: si se interrumpe, al relanzarlo
sigue donde iba. Relanzarlo días después solo descarga lo nuevo. Se detiene en el último bloque
definitivo (*finalized*), que ya no puede cambiar aunque la cadena se reorganice.

Con el plan gratuito de HyperSync (15 peticiones por minuto) baja unos 135.000 eventos por minuto.
La primera vez, Morpho (25,8 millones) tarda algo más de 3 horas.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

import hypersync

from vigia import rpc
from vigia.indexer import aave, masiva, morpho

ABIS = {"morpho": morpho.ABI, "aave": aave.ABI}


def ultimo_definitivo(llamar: rpc.LlamarLote) -> int:
    """Número del último bloque que la red considera definitivo."""
    [respuesta] = llamar([("eth_getBlockByNumber", ["finalized", False])])
    if not respuesta.get("result"):
        sys.exit(f"El RPC no devolvió el bloque definitivo: {respuesta.get('error')}")
    return int(respuesta["result"]["number"], 16)


def variable(nombre: str) -> str:
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        sys.exit(f"Falta {nombre} en .env")
    return valor


async def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ABIS:
        sys.exit(f"Indica el protocolo: {' o '.join(ABIS)}")
    protocolo = sys.argv[1]
    carpeta = Path(f"data/{protocolo}_eventos")
    cliente = hypersync.HypersyncClient(
        hypersync.ClientConfig(
            url="https://base.hypersync.xyz", api_token=variable("ENVIO_API_TOKEN")
        )
    )
    llamar = rpc.cliente_rpc(f"https://base-mainnet.g.alchemy.com/v2/{variable('ALCHEMY_API_KEY')}")
    hasta = min(await cliente.get_height(), ultimo_definitivo(llamar))
    if len(sys.argv) > 2:
        hasta = min(hasta, int(sys.argv[2]))
    # Los aTokens se leen después de fijar el último bloque: así no falta ninguno creado antes.
    filtro = (
        morpho.filtro() if protocolo == "morpho" else aave.filtro(aave.atokens(llamar).values())
    )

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

    contratos = sum(len(c) for c in filtro)
    print(f"Descargando {protocolo} ({contratos} contratos) hasta el bloque {hasta:,}", flush=True)
    total = await masiva.descargar_a_parquet(cliente, filtro, 0, hasta, carpeta, al_avanzar=avanzar)

    print(f"\nTerminado: {total:,} eventos en {(time.monotonic() - inicio) / 60:.1f} min")
    archivos = list(carpeta.glob("*.parquet"))
    tamano = sum(f.stat().st_size for f in archivos) / 1e9
    print(f"Disco: {tamano:.2f} GB en {len(archivos)} archivos")
    nombres = {bytes.fromhex(e.topic0[2:]): e.nombre for e in ABIS[protocolo].values()}
    for topic0, n in sorted(masiva.contar_por_topic0(carpeta).items(), key=lambda kv: -kv[1]):
        print(f"  {nombres.get(topic0, topic0.hex()):<32} {n:>12,}")


if __name__ == "__main__":
    asyncio.run(main())
