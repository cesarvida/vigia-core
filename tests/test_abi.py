from pathlib import Path

import pytest

from vigia.indexer import aave, abi, liquidaciones, mercados, morpho

# topic0 vistos en logs reales de Morpho Blue en Base (descargados en T02).
TOPIC0_REAL = {
    "Liquidate": "0xa4946ede45d0c6f06a0f5ce92c9ad3b4751452d2fe0e25010783bcab57a67e41",
    "CreateMarket": "0xac4b2400f169220b0c0afdde7a0b32e775ba727ea1cb30b35f935cdaab8683ac",
}

SOLIDITY = """
pragma solidity ^0.8.0;
library EventsLib {
    /// @notice Emitted when an event is emitted (esta línea no es un evento).
    event Simple(address indexed who, uint256 amount);
    // event Comentado(uint256 x);
    /* event Bloque(uint256 y); */
    event Largo(
        Id indexed id,
        address caller,
        MarketParams params,
        bool ok
    );
}
"""
ALIAS = {"Id": "bytes32", "MarketParams": "(address,uint256)"}


def test_parsea_eventos_multilinea_e_ignora_comentarios() -> None:
    eventos = abi.parsear_solidity(SOLIDITY, ALIAS)
    assert [e.nombre for e in eventos] == ["Simple", "Largo"]
    largo = eventos[1]
    assert largo.firma == "Largo(bytes32,address,(address,uint256),bool)"
    assert [p.indexed for p in largo.parametros] == [True, False, False, False]
    assert [p.nombre for p in largo.parametros] == ["id", "caller", "params", "ok"]


def test_tipo_sin_traducir_da_error() -> None:
    with pytest.raises(ValueError, match="MarketParams"):
        abi.parsear_solidity("event X(MarketParams p);", {})


def test_firma_canonica_conocida() -> None:
    transfer = abi.parsear_solidity(
        "event Transfer(address indexed from, address indexed to, uint256 value);", {}
    )[0]
    assert transfer.topic0 == "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def test_abi_oficial_de_morpho() -> None:
    assert len(morpho.ABI) == 17
    assert set(morpho.EVENTOS_POSICIONES) <= set(morpho.ABI)
    for nombre, topic0 in TOPIC0_REAL.items():
        assert morpho.ABI[nombre].topic0 == topic0  # el ABI oficial coincide con la cadena


def test_abi_oficial_de_aave() -> None:
    """Los topic0 coinciden con los vistos en logs reales de Aave V3 en Base."""
    assert len(aave.ABI) == 18
    reales = {
        "LiquidationCall": "0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286",
        "Mint": "0x458f5fa412d0f69b08dd84872b0215675cc67bc1d5b6fd93300a1c3878b86196",
        "Burn": "0x4cf25bc1d991c17529c25213d3cc0cda295eeaad5f13f361969b12ea48015f90",
        "BalanceTransfer": "0x4beccb90f994c31aced7a23b5611020728a23d8ec5cddd1a3e9d97b96fda8666",
    }
    for nombre, topic0 in reales.items():
        assert aave.ABI[nombre].topic0 == topic0


def test_el_codigo_usa_las_firmas_del_abi() -> None:
    assert liquidaciones.MORPHO_LIQUIDATE.topic0 == TOPIC0_REAL["Liquidate"]
    assert mercados.CREATE_MARKET.topic0 == TOPIC0_REAL["CreateMarket"]
    assert liquidaciones.MORPHO_LIQUIDATE.direccion == morpho.DIRECCION
    assert liquidaciones.AAVE_LIQUIDATION_CALL.topic0 == aave.ABI["LiquidationCall"].topic0
    assert liquidaciones.AAVE_LIQUIDATION_CALL.direccion == aave.POOL


def test_guardar_y_cargar(tmp_path: Path) -> None:
    eventos = abi.parsear_solidity(SOLIDITY, ALIAS)
    ruta = tmp_path / "abi.json"
    abi.guardar(eventos, {"repositorio": "x"}, ruta)
    assert list(abi.cargar(ruta).values()) == eventos
