"""Comprueba la clave de Alchemy, los nodos de eventos y, si hay token, HyperSync.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/comprobar_claves.py

La ingesta solo necesita ALCHEMY_API_KEY. ENVIO_API_TOKEN hace falta únicamente para descargar el
histórico, así que si falta o ha caducado se avisa y ya está. Solo lee datos públicos de la
blockchain y no imprime nunca las claves.
"""

import asyncio
import os
import sys

import hypersync

from vigia import config, fuentes, rpc
from vigia.indexer import aave, morpho

VENTANA_BLOQUES = 200_000  # ≈ 11 h con bloques de 0,2 s
EVENTOS = {
    "Morpho Blue · Liquidate": morpho.evento("Liquidate"),
    "Aave V3 · LiquidationCall": aave.evento("LiquidationCall"),
}


def comprobar_nodo(nombre: str, url: str) -> int:
    """Último bloque según ese nodo."""
    try:
        llamar = rpc.cliente_rpc(url, reintentos=1)
        red, bloque = llamar([("eth_chainId", []), ("eth_blockNumber", [])])
    except RuntimeError as e:
        sys.exit(f"{nombre}: {e}")
    if red.get("error") or bloque.get("error"):
        sys.exit(f"{nombre}: {red.get('error') or bloque.get('error')}")
    if int(red["result"], 16) != config.BASE:
        sys.exit(f"{nombre}: responde otra red ({int(red['result'], 16)})")
    print(f"{nombre:<10} último bloque {int(bloque['result'], 16):,}")
    return int(bloque["result"], 16)


async def comprobar_hypersync(token: str) -> None:
    """Cuenta liquidaciones recientes. Si el token no vale, lo dice sin terminar con error."""
    # Pocos reintentos: aquí solo se quiere saber si contesta.
    cliente = fuentes.cliente_hypersync(reintentos=1, timeout_ms=30_000)
    try:
        altura = int(await cliente.get_height())
        print(f"{'HyperSync':<10} último bloque {altura:,}")
        for nombre, evento in EVENTOS.items():
            total, bloque = 0, altura - VENTANA_BLOQUES
            while bloque < altura:
                consulta = hypersync.Query(
                    from_block=bloque,
                    to_block=altura,
                    logs=[
                        hypersync.LogSelection(address=[evento.direccion], topics=[[evento.topic0]])
                    ],
                    field_selection=hypersync.FieldSelection(log=[hypersync.LogField.BLOCK_NUMBER]),
                )
                resp = await cliente.get(consulta)
                total += len(resp.data.logs)
                bloque = resp.next_block
            print(f"{'':<10} {nombre}: {total} eventos en los últimos {VENTANA_BLOQUES:,} bloques")
    except Exception as e:  # la biblioteca no tiene excepciones propias
        print(f"HyperSync no responde: {str(e).replace(token, '***')}")
        print("Solo hace falta para descargar el histórico: la ingesta no lo usa.")


def main() -> None:
    alchemy, _ = config.nodos()
    publicnode, tenderly = config.NODOS_DE_EVENTOS
    alturas = [
        comprobar_nodo("Alchemy", alchemy),
        comprobar_nodo("PublicNode", publicnode),
        comprobar_nodo("Tenderly", tenderly),
    ]
    diferencia = max(alturas) - min(alturas)
    estado = "bien" if diferencia < 100 else "alguna fuente va retrasada"
    print(f"Diferencia entre nodos: {diferencia} bloques ({estado})")

    token = os.environ.get("ENVIO_API_TOKEN")
    if token:
        asyncio.run(comprobar_hypersync(token))
    else:
        print("HyperSync: sin ENVIO_API_TOKEN (solo hace falta para descargar el histórico)")


if __name__ == "__main__":
    main()
