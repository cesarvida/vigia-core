"""Comprueba que ALCHEMY_API_KEY y ENVIO_API_TOKEN funcionan contra Base.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/comprobar_claves.py

Solo lee datos públicos de la blockchain. No imprime nunca las claves.
"""

import asyncio
import os
import sys

import httpx
import hypersync

BASE_CHAIN_ID = 8453
HYPERSYNC_URL = "https://base.hypersync.xyz"
VENTANA_BLOQUES = 200_000  # ≈ 11 h con bloques de 0,2 s (Base desde 2026)

MORPHO_BLUE = "0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb"
AAVE_V3_POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"
EVENTOS = {
    "Morpho Blue · Liquidate": (
        MORPHO_BLUE,
        "Liquidate(bytes32 indexed id, address indexed caller, address indexed borrower, "
        "uint256 repaidAssets, uint256 repaidShares, uint256 seizedAssets, "
        "uint256 badDebtAssets, uint256 badDebtShares)",
    ),
    "Aave V3 · LiquidationCall": (
        AAVE_V3_POOL,
        "LiquidationCall(address indexed collateralAsset, address indexed debtAsset, "
        "address indexed user, uint256 debtToCover, uint256 liquidatedCollateralAmount, "
        "address liquidator, bool receiveAToken)",
    ),
}


def leer_clave(nombre: str) -> str:
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        sys.exit(f"Falta {nombre} en .env")
    return valor


def ocultar(texto: str, *secretos: str) -> str:
    for s in secretos:
        texto = texto.replace(s, "***")
    return texto


def comprobar_alchemy(clave: str) -> int:
    url = f"https://base-mainnet.g.alchemy.com/v2/{clave}"
    lote = [
        {"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []},
        {"jsonrpc": "2.0", "id": 2, "method": "eth_blockNumber", "params": []},
    ]
    try:
        r = httpx.post(url, json=lote, timeout=15)
        r.raise_for_status()
    except httpx.HTTPError as e:
        sys.exit(f"Alchemy: error -> {ocultar(str(e), clave)}")
    res = {x["id"]: x for x in r.json()}
    if "error" in res[1] or "error" in res[2]:
        sys.exit(f"Alchemy: error -> {res[1].get('error') or res[2].get('error')}")
    chain_id = int(res[1]["result"], 16)
    bloque = int(res[2]["result"], 16)
    estado = "OK" if chain_id == BASE_CHAIN_ID else f"ERROR: se esperaba {BASE_CHAIN_ID}"
    print(f"Alchemy   · chain id {chain_id} ({estado}) · último bloque {bloque:,}")
    return bloque


async def contar_logs(
    cliente: hypersync.HypersyncClient, direccion: str, topic0: str, desde: int, hasta: int
) -> int:
    total, bloque = 0, desde
    while bloque < hasta:
        consulta = hypersync.Query(
            from_block=bloque,
            to_block=hasta,
            logs=[hypersync.LogSelection(address=[direccion], topics=[[topic0]])],
            field_selection=hypersync.FieldSelection(log=[hypersync.LogField.BLOCK_NUMBER]),
        )
        resp = await cliente.get(consulta)
        total += len(resp.data.logs)
        bloque = resp.next_block
    return total


async def comprobar_hypersync(token: str) -> int:
    cliente = hypersync.HypersyncClient(hypersync.ClientConfig(url=HYPERSYNC_URL, api_token=token))
    try:
        altura = await cliente.get_height()
    except Exception as e:
        sys.exit(f"HyperSync: error -> {ocultar(str(e), token)}")
    print(f"HyperSync · altura {altura:,}")
    desde = altura - VENTANA_BLOQUES
    for nombre, (direccion, firma) in EVENTOS.items():
        n = await contar_logs(
            cliente, direccion, hypersync.signature_to_topic0(firma), desde, altura
        )
        print(f"            {nombre}: {n} eventos en los últimos {VENTANA_BLOQUES:,} bloques")
    return altura


def main() -> None:
    clave_alchemy = leer_clave("ALCHEMY_API_KEY")
    token_envio = leer_clave("ENVIO_API_TOKEN")
    bloque_alchemy = comprobar_alchemy(clave_alchemy)
    altura_hypersync = asyncio.run(comprobar_hypersync(token_envio))
    diferencia = abs(bloque_alchemy - altura_hypersync)
    estado = "OK" if diferencia < 100 else "revisar: alguna fuente va retrasada"
    print(f"Diferencia entre fuentes: {diferencia} bloques ({estado})")


if __name__ == "__main__":
    main()
