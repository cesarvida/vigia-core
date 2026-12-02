import pytest
from hypothesis import given
from hypothesis import strategies as st

from vigia.indexer import mercados as M
from vigia.indexer.eventos import LogCrudo

WAD = M.WAD
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
CBBTC = "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf"


def palabra_dir(direccion: str) -> str:
    return "0" * 24 + direccion.removeprefix("0x")


def create_market(market_id: str, lltv: int, bloque: int = 20_000_000) -> LogCrudo:
    return LogCrudo(
        bloque=bloque,
        ts=1_730_000_000,
        tx_hash="0xabc",
        log_index=1,
        topics=(M.CREATE_MARKET.topic0, market_id),
        data="0x"
        + palabra_dir(USDC)  # loanToken
        + palabra_dir(CBBTC)  # collateralToken
        + palabra_dir("0x1111111111111111111111111111111111111111")  # oracle
        + palabra_dir("0x2222222222222222222222222222222222222222")  # irm
        + f"{lltv:064x}",
    )


def test_topic0_de_create_market() -> None:
    assert M.CREATE_MARKET.topic0 == (
        "0xac4b2400f169220b0c0afdde7a0b32e775ba727ea1cb30b35f935cdaab8683ac"
    )


@pytest.mark.parametrize(
    ("lltv", "esperado"),
    [  # valores del plan (extra.json, sección 4.7)
        ("0.385", 1.15),
        ("0.625", 1.1267605633802817),
        ("0.770", 1.0741138560687433),
        ("0.860", 1.0438413361169103),
        ("0.915", 1.0261672652642382),
        ("0.945", 1.0167768174885698),
    ],
)
def test_lif_coincide_con_el_plan(lltv: str, esperado: float) -> None:
    lltv_wad = int(float(lltv) * 1000) * WAD // 1000
    assert M.lif_wad(lltv_wad) / WAD == pytest.approx(esperado, abs=1e-12)


@given(st.integers(min_value=0, max_value=WAD), st.integers(min_value=0, max_value=WAD))
def test_lif_entre_1_y_1_15_y_no_sube_con_el_lltv(a: int, b: int) -> None:
    bajo, alto = min(a, b), max(a, b)
    assert WAD <= M.lif_wad(alto) <= M.lif_wad(bajo) <= M.LIF_MAXIMO


def test_lltv_fuera_de_rango() -> None:
    with pytest.raises(ValueError):
        M.lif_wad(WAD + 1)


def test_decodifica_create_market() -> None:
    f = M.decodificar_create_market(create_market("0x" + "ab" * 32, 86 * 10**16))
    assert f["token_prestado"] == USDC
    assert f["token_colateral"] == CBBTC
    assert f["lltv"] == str(86 * 10**16)
    assert f["lltv_f"] == 0.86
    assert f["lif_f"] == pytest.approx(1.0438413361169103, abs=1e-12)


def test_mercado_duplicado_da_error() -> None:
    log = create_market("0x" + "ab" * 32, 86 * 10**16)
    with pytest.raises(ValueError):
        M.a_tabla([log, log])
