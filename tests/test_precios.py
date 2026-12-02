from datetime import date

import httpx
import polars as pl
import pytest

from vigia import precios, valoracion

USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
CBBTC = "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf"
RARO = "0x0000000000000000000000000000000000000bad"  # DefiLlama no lo conoce
D0 = date(2026, 9, 26)
T0 = precios.inicio_dia(D0)  # 26-sep-2026 00:00 UTC
DIA = 86_400


def test_inicio_dia() -> None:
    assert T0 == 1_790_380_800


def servidor(peticiones: list[str], limitar: int = 0) -> httpx.MockTransport:
    def responder(r: httpx.Request) -> httpx.Response:
        peticiones.append(r.url.path)
        if len(peticiones) <= limitar:
            return httpx.Response(429)
        return httpx.Response(
            200,
            json={
                "coins": {
                    f"base:{USDC}": {
                        "confidence": 0.99,
                        "prices": [{"timestamp": T0 + i * DIA, "price": 1.0} for i in range(3)],
                    },
                    f"base:{CBBTC}": {
                        "confidence": 0.99,
                        "prices": [
                            {"timestamp": T0 + i * DIA, "price": 84_000.0 + i} for i in range(4)
                        ],  # un día de más: se descarta
                    },
                }
            },
        )

    return httpx.MockTransport(responder)


def test_precios_diarios() -> None:
    pedidas: list[str] = []
    tabla = precios.precios_diarios(
        [CBBTC, USDC.upper().replace("0X", "0x"), RARO], D0, 3, transport=servidor(pedidas)
    )
    assert len(pedidas) == 1  # 3 tokens caben en un lote
    assert "base:" + RARO in pedidas[0]
    assert tabla.height == 6  # 2 tokens conocidos x 3 días; el raro no aparece
    assert tabla.filter(pl.col("direccion") == CBBTC)["precio"].to_list() == [
        84_000.0,
        84_001.0,
        84_002.0,
    ]
    assert tabla["dia"].min() == D0


def test_precios_reintenta_si_limita() -> None:
    pedidas: list[str] = []
    esperas: list[float] = []
    tabla = precios.precios_diarios(
        [USDC], D0, 3, espera=esperas.append, transport=servidor(pedidas, limitar=2)
    )
    assert esperas == [1.0, 2.0]
    assert tabla.height > 0


def test_ninguna_peticion_pasa_de_500_datos() -> None:
    """DefiLlama responde 400 si tokens x días > 500: con 63 días caben 7 tokens."""
    pedidas: list[str] = []
    tokens = [f"0x{i:040x}" for i in range(20)]
    precios.precios_diarios(tokens, D0, 63, lote=20, transport=servidor(pedidas))
    por_peticion = [ruta.count("base:") for ruta in pedidas]
    assert por_peticion == [7, 7, 6]
    assert max(por_peticion) * 63 <= precios.MAX_PUNTOS


def test_error_de_defillama_muestra_su_mensaje() -> None:
    transporte = httpx.MockTransport(lambda r: httpx.Response(400, json={"message": "demasiado"}))
    with pytest.raises(RuntimeError, match="demasiado"):
        precios.precios_diarios([USDC], D0, 3, transport=transporte)


# --------------------------------------------------------------------------- valoración

TOKENS = pl.DataFrame(
    {
        "direccion": [USDC, CBBTC, RARO],
        "simbolo": ["USDC", "cbBTC", "RARO"],
        "decimales": [6, 8, 18],
    }
)
PRECIOS = pl.DataFrame(
    {
        "direccion": [USDC, USDC, CBBTC, CBBTC],
        "dia": [D0, date(2026, 9, 27), D0, date(2026, 9, 27)],
        "precio": [1.0, 1.0, 80_000.0, 90_000.0],
        "confianza": [0.99] * 4,
    }
)
MERCADOS = pl.DataFrame(
    {
        "market_id": ["0xm1", "0xm2"],
        "token_prestado": [USDC, USDC],
        "token_colateral": [CBBTC, RARO],
        "lltv_f": [0.86, 0.86],
        "lif_f": [1.0438, 1.0438],
    }
)


def test_valorar_morpho_usa_el_precio_del_dia_utc() -> None:
    liq = pl.DataFrame(
        {
            "ts": [T0 + DIA - 1, T0 + DIA, T0 + 10],  # 26-sep 23:59:59 · 27-sep 00:00 · 26-sep
            "market_id": ["0xm1", "0xm1", "0xm2"],
            "repaid_assets": ["8600000000", "8600000000", "1000000"],  # 8.600 y 1 USDC
            "seized_assets": ["11250000", "10000000", str(10**18)],  # 0,1125 y 0,1 cbBTC; 1 RARO
            "bad_debt_assets": ["0", "0", "0"],
        }
    )
    v = valoracion.valorar_morpho(liq, MERCADOS, TOKENS, PRECIOS)
    assert v["repaid_usd"].to_list() == pytest.approx([8_600.0, 8_600.0, 1.0])
    assert v["seized_usd"][0] == pytest.approx(9_000.0)  # 0,1125 x 80.000 (26-sep)
    assert v["seized_usd"][1] == pytest.approx(9_000.0)  # 0,1 x 90.000 (27-sep)
    assert v["seized_usd"][2] is None  # sin precio: vacío, nunca un valor inventado


def test_valorar_aave() -> None:
    liq = pl.DataFrame(
        {
            "ts": [T0 + 5],
            "activo_deuda": [CBBTC],
            "activo_colateral": [USDC],
            "debt_to_cover": ["237"],
            "liquidated_collateral": ["209306"],
        }
    )
    v = valoracion.valorar_aave(liq, TOKENS, PRECIOS)
    assert v["debt_usd"][0] == pytest.approx(237 / 1e8 * 80_000)  # ≈ 0,19 $
    assert v["collateral_usd"][0] == pytest.approx(0.209306)
