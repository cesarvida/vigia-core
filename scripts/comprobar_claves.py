"""Comprueba que ALCHEMY_API_KEY y ENVIO_API_TOKEN funcionan contra Base.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/comprobar_claves.py

Solo lee datos públicos de la blockchain. No imprime nunca las claves.
"""

import asyncio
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


async def comprobar_hypersync() -> int:
    cliente = fuentes.cliente_hypersync()
    try:
        altura = int(await cliente.get_height())
    except Exception as e:  # la biblioteca no tiene excepciones propias
        sys.exit(f"HyperSync: {str(e).replace(config.variable('ENVIO_API_TOKEN'), '***')}")
    print(f"{'HyperSync':<10} último bloque {altura:,}")
    for nombre, evento in EVENTOS.items():
        total, bloque = 0, altura - VENTANA_BLOQUES
        while bloque < altura:
            consulta = hypersync.Query(
                from_block=bloque,
                to_block=altura,
                logs=[hypersync.LogSelection(address=[evento.direccion], topics=[[evento.topic0]])],
                field_selection=hypersync.FieldSelection(log=[hypersync.LogField.BLOCK_NUMBER]),
            )
            resp = await cliente.get(consulta)
            total += len(resp.data.logs)
            bloque = resp.next_block
        print(f"{'':<10} {nombre}: {total} eventos en los últimos {VENTANA_BLOQUES:,} bloques")
    return altura


def main() -> None:
    alchemy, respaldo = config.nodos()
    alturas = [
        comprobar_nodo("Alchemy", alchemy),
        comprobar_nodo("Respaldo", respaldo),
        asyncio.run(comprobar_hypersync()),
    ]
    diferencia = max(alturas) - min(alturas)
    estado = "bien" if diferencia < 100 else "alguna fuente va retrasada"
    print(f"Diferencia entre fuentes: {diferencia} bloques ({estado})")


if __name__ == "__main__":
    main()
