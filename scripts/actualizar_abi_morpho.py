"""Regenera src/vigia/indexer/abis/morpho_blue.json desde el repositorio oficial de Morpho Blue.

Uso (desde la raíz de vigia-core):
    uv run python scripts/actualizar_abi_morpho.py

Baja src/libraries/EventsLib.sol de la etiqueta fijada (la versión desplegada, v1.0.0) y guarda
solo la descripción de los eventos, con su procedencia. No copia el código fuente de Morpho.
"""

from pathlib import Path

import httpx

from vigia.indexer import abi

REPO = "morpho-org/morpho-blue"
ETIQUETA = "v1.0.0"
COMMIT = "55d2d99304fb3fb930c688462ae2ccabb1d533ad"  # commit de la etiqueta v1.0.0
ARCHIVO = "src/libraries/EventsLib.sol"
ALIAS = {
    "Id": "bytes32",  # type Id is bytes32 (IMorpho.sol)
    # struct MarketParams: loanToken, collateralToken, oracle, irm, lltv
    "MarketParams": "(address,address,address,address,uint256)",
}
DESTINO = Path(__file__).resolve().parents[1] / "src/vigia/indexer/abis/morpho_blue.json"


def main() -> None:
    url = f"https://raw.githubusercontent.com/{REPO}/{COMMIT}/{ARCHIVO}"
    codigo = httpx.get(url, timeout=30).raise_for_status().text
    eventos = abi.parsear_solidity(codigo, ALIAS)
    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    abi.guardar(
        eventos,
        {
            "repositorio": f"https://github.com/{REPO}",
            "etiqueta": ETIQUETA,
            "commit": COMMIT,
            "archivo": ARCHIVO,
        },
        DESTINO,
    )
    print(f"{len(eventos)} eventos -> {DESTINO}")
    for e in eventos:
        print(f"  {e.topic0}  {e.firma}")


if __name__ == "__main__":
    main()
