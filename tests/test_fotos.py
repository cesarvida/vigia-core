"""Tests de las cifras de las fotos."""

import struct

import pytest

from vigia.indexer.aave_posiciones import RAY, V3_5, Posicion, Reglas
from vigia.indexer.morpho_posiciones import DeudaMercado
from vigia.risk import fotos, salud
from vigia.risk.salud import WAD, SaldoAave

ETH = 10**18
USDC = 10**6
ESCALA = salud.ESCALA_ORACULO_MORPHO
LLTV_86 = 86 * WAD // 100
PRECIO_ETH = 2_000 * USDC * ESCALA // ETH
"""Lo que da el oráculo de un mercado WETH/USDC con el ETH a 2.000 USDC."""


# ------------------------------------------------------------------------------- Morpho Blue


def test_morpho_weth_contra_usdc() -> None:
    """1 WETH (18 decimales) de garantía y 1.000 USDC (6) de deuda, con un LLTV del 86 %.

    HF = 2.000 · 86 % / 1.000 = 1,72. El USDC a 0,999 $, para ver que los dólares salen de él.
    """
    c = fotos.morpho(ETH, 1_000 * USDC, PRECIO_ETH, LLTV_86, 18, 6, 0.999)
    assert c.garantia == pytest.approx(1.0)
    assert c.deuda == pytest.approx(1_000.0)
    assert c.garantia_usd == pytest.approx(2_000 * 0.999)
    assert c.deuda_usd == pytest.approx(1_000 * 0.999)
    assert c.hf == pytest.approx(1.72)


def test_morpho_usdc_contra_weth() -> None:
    """Al revés: 4.000 USDC de garantía y 1 WETH de deuda, con el ETH a 2.000 $ y un LLTV del 77 %.

    El oráculo da unidades mínimas de WETH por unidad mínima de USDC: el valor de la garantía sale
    en unidades mínimas de WETH. HF = 4.000 · 77 % / 2.000 = 1,54.
    """
    precio = ETH // 2_000 * ESCALA // USDC
    c = fotos.morpho(4_000 * USDC, ETH, precio, 77 * WAD // 100, 6, 18, 2_000.0)
    assert c.garantia == pytest.approx(4_000.0)
    assert c.deuda == pytest.approx(1.0)
    assert c.garantia_usd == pytest.approx(4_000.0)
    assert c.deuda_usd == pytest.approx(2_000.0)
    assert c.hf == pytest.approx(1.54)


def test_morpho_cifras_con_decimales() -> None:
    """Cantidades que no son redondas: 1,50025 WETH de garantía y 1.234,5 USDC de deuda."""
    c = fotos.morpho(1_500_250 * 10**12, 1_234_500_000, PRECIO_ETH, LLTV_86, 18, 6, 0.999)
    assert c.garantia == pytest.approx(1.50025)
    assert c.deuda == pytest.approx(1_234.5)
    assert c.garantia_usd == pytest.approx(3_000.5 * 0.999)
    assert c.deuda_usd == pytest.approx(1_234.5 * 0.999)
    assert c.hf == pytest.approx(3_000.5 * 0.86 / 1_234.5)


def test_morpho_sin_deuda() -> None:
    """No debe nada, pero la garantía se cuenta igual."""
    c = fotos.morpho(ETH, 0, PRECIO_ETH, LLTV_86, 18, 6, 0.999)
    assert c.garantia == pytest.approx(1.0)
    assert c.garantia_usd == pytest.approx(2_000 * 0.999)
    assert c.deuda == 0.0
    assert c.deuda_usd == 0.0
    assert c.hf is None


def test_morpho_deuda_sin_garantia() -> None:
    """Deuda mala: el HF es 0, que no es lo mismo que «sin deuda» (None)."""
    c = fotos.morpho(0, 1_000 * USDC, PRECIO_ETH, LLTV_86, 18, 6, 1.0)
    assert c.garantia_usd == 0.0
    assert c.hf == 0.0


def test_morpho_sin_precio_en_dolares() -> None:
    """Sin el precio del USDC no hay dólares, pero el resto, HF incluido, sí."""
    c = fotos.morpho(ETH, 1_000 * USDC, PRECIO_ETH, LLTV_86, 18, 6, None)
    assert (c.garantia_usd, c.deuda_usd) == (None, None)
    assert c.garantia == pytest.approx(1.0)
    assert c.deuda == pytest.approx(1_000.0)
    assert c.hf == pytest.approx(1.72)


def test_morpho_hf_con_los_redondeos_del_contrato() -> None:
    """3 de garantía a 1/2 → el contrato cuenta 1, no 1,5: debiendo 1, HF = 1.

    Con ``==`` y no ``approx``: un HF de 1 está sano y no puede verse como 0,99999994.
    """
    c = fotos.morpho(3, 1, ESCALA // 2, WAD, 0, 0, 1.0)
    assert c.hf == 1.0


def test_morpho_los_dos_redondeos() -> None:
    """El mismo 1, con un LLTV del 80 %: el contrato cuenta 0 (0,8 hacia abajo)."""
    c = fotos.morpho(3, 1, ESCALA // 2, 8 * WAD // 10, 0, 0, 1.0)
    assert c.hf == 0.0


def test_deuda_al_dia() -> None:
    """Con 0 segundos no cambia; si no, crece x + x²/2 + x³/6, con x = tasa · segundos."""
    deuda = DeudaMercado(10**12, 10**18)  # activos y participaciones, muy distintos a propósito
    tasa = WAD // 10**9
    assert fotos.deuda_al_dia(deuda, tasa, 0) == deuda
    # x = 0,001: el interés es 10¹² · 0,0010005001666…, hacia abajo, y solo crecen los activos
    assert fotos.deuda_al_dia(deuda, tasa, 10**6) == DeudaMercado(1_001_000_500_166, 10**18)
    with pytest.raises(ValueError, match="posterior al bloque"):
        fotos.deuda_al_dia(deuda, tasa, -1)


# ------------------------------------------------------------------------------------ Aave V3

WETH = bytes.fromhex("11" * 20)  # direcciones cualesquiera
OTRO = bytes.fromhex("22" * 20)
DUENO = bytes.fromhex("aa" * 20)


def test_saldos_aave_redondea_como_el_contrato_y_usa_el_emode() -> None:
    """3 escalados a 1,5 (depositado) son 4,5 → 4; a 2,5 (deuda) son 7,5 → 8.

    El segundo activo, fuera del e-Mode, toma su propio índice, precio, decimales, umbral y premio.
    """
    reglas = Reglas(
        liquidacion={WETH: (8_000, 10_500), OTRO: (7_800, 10_600)},
        decimales={WETH: 18, OTRO: 6},
        emodes={1: (9_300, 10_200, frozenset({WETH}))},
    )
    posiciones = [
        Posicion(WETH, DUENO, depositado=3, deuda=3, garantia=False, emode=1),
        Posicion(OTRO, DUENO, depositado=10, deuda=0, garantia=True, emode=1),
    ]
    indices = {WETH: (3 * RAY // 2, 5 * RAY // 2), OTRO: (2 * RAY, 3 * RAY)}
    precios = {WETH: 2_000 * 10**8, OTRO: 10**8}
    assert fotos.saldos_aave(posiciones, indices, precios, reglas, V3_5) == [
        SaldoAave(4, 8, False, 2_000 * 10**8, 18, 9_300, 10_200),
        SaldoAave(20, 0, True, 10**8, 6, 7_800, 10_600),
    ]
    # Antes de la v3.5 los dos lados se redondeaban al más cercano
    [antes, _] = fotos.saldos_aave(posiciones, indices, precios, reglas, V3_5 - 1)
    assert (antes.depositado, antes.deuda) == (5, 8)


def test_aave_solo_cuenta_la_garantia_activada() -> None:
    """1 WETH de garantía (80 %), 500 USDC depositados sin usarlos de garantía y 1.000 de deuda.

    HF = 2.000 · 80 % / 1.000 = 1,6.
    """
    weth = SaldoAave(ETH, 0, True, 2_000 * 10**8, 18, 8_000)
    libre = SaldoAave(500 * USDC, 0, False, 10**8, 6, 7_800)
    deuda = SaldoAave(0, 1_000 * USDC, False, 10**8, 6, 7_800)
    c = fotos.aave([weth, libre, deuda])
    assert (c.garantia, c.deuda) == (None, None)
    assert c.garantia_usd == pytest.approx(2_000.0)
    assert c.deuda_usd == pytest.approx(1_000.0)
    assert c.hf == pytest.approx(1.6)
    assert fotos.aave([weth]).hf is None


def test_aave_sin_umbral_no_es_garantia() -> None:
    """Un activo con umbral 0 no cuenta, aunque el usuario lo tenga activado como garantía."""
    weth = SaldoAave(ETH, 0, True, 2_000 * 10**8, 18, 8_000)
    sin_umbral = SaldoAave(500 * USDC, 0, True, 10**8, 6, 0)
    assert fotos.aave([weth, sin_umbral]).garantia_usd == pytest.approx(2_000.0)
    assert fotos.aave([]) == fotos.Cifras(None, None, 0.0, 0.0, None)


def test_aave_un_hf_por_debajo_de_uno_no_se_redondea_a_uno() -> None:
    """HF = WAD - 1: liquidable. Tiene que seguir siendo < 1 también en una columna ``real``."""
    garantia = SaldoAave(WAD - 1, 0, True, 1, 0, 10_000)
    deuda = SaldoAave(0, WAD, False, 1, 0, 10_000)
    assert salud.aave([garantia, deuda]) == WAD - 1
    hf = fotos.aave([garantia, deuda]).hf
    assert hf is not None
    assert struct.unpack("f", struct.pack("f", hf))[0] < 1.0
