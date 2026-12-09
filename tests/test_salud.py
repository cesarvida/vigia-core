"""Tests del factor de salud."""

from vigia.risk import salud
from vigia.risk.salud import WAD, SaldoAave

ETH = 10**18
USDC = 10**6


def test_morpho_hf() -> None:
    """1 ETH a 2.000 USDC con un LLTV del 86 %: se pueden pedir 1.720 USDC. Se deben 1.000."""
    precio = 2_000 * USDC * salud.ESCALA_ORACULO_MORPHO // ETH  # unidades mínimas de USDC por wei
    lltv = 86 * WAD // 100
    assert salud.morpho(ETH, 1_000 * USDC, precio, lltv) == 172 * WAD // 100
    assert salud.morpho(ETH, 0, precio, lltv) == salud.SIN_DEUDA


def test_morpho_redondea_a_la_baja_lo_que_se_puede_pedir() -> None:
    """3 de garantía a 1/2 → 1 (no 1,5); con un LLTV del 100 %, debiendo 1, HF = 1."""
    assert salud.morpho(3, 1, salud.ESCALA_ORACULO_MORPHO // 2, WAD) == WAD


def saldo(**cambios: int | bool) -> SaldoAave:
    """1 ETH a 2.000 $ como garantía, con un umbral del 80 %, y nada de deuda."""
    datos: dict[str, int | bool] = {
        "depositado": ETH, "deuda": 0, "garantia": True, "precio": 2_000 * 10**8,
        "decimales": 18, "umbral": 8_000,
    } | cambios  # fmt: skip
    return SaldoAave(**datos)  # type: ignore[arg-type]


def test_aave_hf() -> None:
    """2.000 $ · 80 % / 1.000 $ = 1,6."""
    deuda = saldo(depositado=0, deuda=1_000 * USDC, precio=10**8, decimales=6, umbral=0)
    assert salud.aave([saldo(), deuda]) == 16 * WAD // 10
    assert salud.aave([saldo()]) == salud.SIN_DEUDA


def test_aave_solo_cuenta_lo_que_es_garantia() -> None:
    deuda = saldo(depositado=0, deuda=1_000 * USDC, precio=10**8, decimales=6)
    assert salud.aave([saldo(), saldo(garantia=False), deuda]) == 16 * WAD // 10
    assert salud.aave([saldo(garantia=False), deuda]) == 0


def test_aave_redondea_contra_el_usuario() -> None:
    """La garantía en dólares, hacia abajo; la deuda, hacia arriba.

    1,5 unidades de dólar de garantía cuentan 1; 0,5 de deuda cuentan 1. Con un umbral del 100 %,
    HF = 1.
    """
    garantia = saldo(depositado=15, precio=1, decimales=1, umbral=10_000)
    deuda = saldo(depositado=0, deuda=1, precio=5, decimales=1)
    assert salud.aave([garantia, deuda]) == WAD
