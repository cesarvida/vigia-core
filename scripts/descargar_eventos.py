"""Descarga a Parquet todo el histórico de eventos de un protocolo en Base.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/descargar_eventos.py morpho|aave [hasta]

Guarda en data/morpho_eventos/ o data/aave_eventos/. Es reanudable: si se interrumpe, al relanzarlo
sigue donde iba. Relanzarlo días después solo descarga lo nuevo. Se detiene en el último bloque
definitivo (*finalized*), que ya no puede cambiar aunque la cadena se reorganice.

Con el plan gratuito de HyperSync (15 peticiones por minuto) baja unos 135.000 eventos por minuto:
la primera vez, Morpho (26 millones) tarda algo más de 3 horas y Aave (41 millones), unas 5.
"""

import argparse
import asyncio
import logging
import time
from collections import Counter
from pathlib import Path

from vigia import config, fuentes
from vigia.indexer import bloques, masiva
from vigia.indexer.protocolos import PROTOCOLOS

log = logging.getLogger("descarga")


async def main() -> None:
    opciones = argparse.ArgumentParser(description="Descarga el histórico de eventos a Parquet")
    opciones.add_argument("protocolo", choices=PROTOCOLOS)
    opciones.add_argument("hasta", type=int, nargs="?", help="último bloque (si no, el definitivo)")
    args = opciones.parse_args()
    config.iniciar_log()

    protocolo = PROTOCOLOS[args.protocolo]
    carpeta = Path(f"data/{protocolo.nombre}_eventos")
    cliente, llamar = fuentes.cliente_hypersync(), fuentes.nodo()
    hasta: int = min(await cliente.get_height(), bloques.ultimo_definitivo(llamar)[0])
    if args.hasta:
        hasta = min(hasta, args.hasta)
    # Los contratos se leen después de fijar el último bloque: así no falta ninguno creado antes.
    filtro = protocolo.filtro(llamar)

    inicio = time.monotonic()
    ultimo_aviso = 0.0

    def avanzar(bloque: int, filas: int) -> None:
        nonlocal ultimo_aviso
        ahora = time.monotonic()
        if ahora - ultimo_aviso >= 60 or bloque > hasta:
            ultimo_aviso = ahora
            log.info("bloque %s de %s (%.1f %%), %s eventos", f"{bloque:,}", f"{hasta:,}",
                     100 * bloque / hasta, f"{filas:,}")  # fmt: skip

    contratos = sum(len(c) for c in filtro)
    log.info("%s: %s contratos, hasta el bloque %s", protocolo.nombre, contratos, f"{hasta:,}")
    total = await masiva.descargar_a_parquet(cliente, filtro, 0, hasta, carpeta, al_avanzar=avanzar)

    archivos = sorted(carpeta.glob("eventos_*.parquet"))
    tamano = sum(f.stat().st_size for f in archivos) / 1e9
    minutos = (time.monotonic() - inicio) / 60
    log.info("Terminado en %.1f min", minutos)
    print(f"{total:,} eventos en {len(archivos)} archivos ({tamano:.2f} GB)")
    por_evento: Counter[bytes] = Counter()
    for (_, topic0), n in masiva.contar(archivos).items():
        por_evento[topic0] += n
    for topic0, n in por_evento.most_common():
        print(f"  {protocolo.eventos.get(topic0, topic0.hex()):<32} {n:>12,}")


if __name__ == "__main__":
    asyncio.run(main())
