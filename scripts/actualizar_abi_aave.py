"""Regenera src/vigia/indexer/abis/aave_v3.json desde el repositorio oficial de Aave V3.

Uso (desde la raíz de vigia-core):
    uv run python scripts/actualizar_abi_aave.py

Baja las interfaces del Pool y de las fichas (aToken y variableDebtToken) de la etiqueta fijada y
guarda solo la descripción de los eventos, con su procedencia. No copia el código fuente de Aave.
"""

from pathlib import Path

import httpx

from vigia.indexer import abi

REPO = "aave-dao/aave-v3-origin"
ETIQUETA = "v3.7.0"
COMMIT = "cff15de6d1271b0c800fc001f4aea4c263e8a597"  # commit de la etiqueta v3.7.0
CARPETA = "src/contracts/interfaces"
ARCHIVOS = ("IPool.sol", "IScaledBalanceToken.sol", "IAToken.sol")
ALIAS = {"DataTypes.InterestRateMode": "uint8"}  # un enum se codifica como uint8
DESTINO = Path(__file__).resolve().parents[1] / "src/vigia/indexer/abis/aave_v3.json"


def main() -> None:
    eventos = []
    for archivo in ARCHIVOS:
        url = f"https://raw.githubusercontent.com/{REPO}/{COMMIT}/{CARPETA}/{archivo}"
        codigo = httpx.get(url, timeout=30).raise_for_status().text
        eventos += abi.parsear_solidity(codigo, ALIAS)
    if len({e.nombre for e in eventos}) != len(eventos):
        raise SystemExit("Hay dos eventos con el mismo nombre en archivos distintos")
    abi.guardar(
        eventos,
        {
            "repositorio": f"https://github.com/{REPO}",
            "etiqueta": ETIQUETA,
            "commit": COMMIT,
            "archivo": ", ".join(f"{CARPETA}/{a}" for a in ARCHIVOS),
        },
        DESTINO,
    )
    print(f"{len(eventos)} eventos -> {DESTINO}")
    for e in eventos:
        print(f"  {e.topic0}  {e.firma}")


if __name__ == "__main__":
    main()
