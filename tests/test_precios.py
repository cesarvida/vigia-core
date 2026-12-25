import json
from collections.abc import Sequence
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


def servidor(
    peticiones: list[str], fallos: Sequence[httpx.Response | Exception] = ()
) -> tuple[precios.ClienteDefiLlama, list[float]]:
    """DefiLlama de mentira. Antes de responder bien, da los ``fallos`` uno a uno."""
    esperas: list[float] = []
    pendientes = list(fallos)

    def responder(r: httpx.Request) -> httpx.Response:
        peticiones.append(r.url.path)
        if pendientes:
            fallo = pendientes.pop(0)
            if isinstance(fallo, Exception):
                raise fallo
            return fallo
        return httpx.Response(
            200,
            json={
                "coins": {
                    f"base:{USDC}": {
                        "confidence": 0.99,
                        "price": 1.0,
                        "prices": [{"timestamp": T0 + i * DIA, "price": 1.0} for i in range(3)],
                    },
                    f"base:{CBBTC}": {
                        "confidence": 0.99,
                        "price": 84_000.0,
                        "prices": [
                            {"timestamp": T0 + i * DIA, "price": 84_000.0 + i} for i in range(4)
                        ],  # un día de más: se descarta
                    },
                }
            },
        )

    transporte = httpx.MockTransport(responder)
    return precios.ClienteDefiLlama(espera=esperas.append, transport=transporte), esperas


def test_precios_diarios() -> None:
    pedidas: list[str] = []
    cliente, _ = servidor(pedidas)
    direcciones = [CBBTC, USDC.upper().replace("0X", "0x"), RARO]
    tabla = precios.precios_diarios(direcciones, D0, 3, cliente=cliente)
    assert len(pedidas) == 1  # 3 tokens caben en un lote
    assert "base:" + RARO in pedidas[0]
    assert tabla.schema == precios.ESQUEMA
    assert tabla.height == 6  # 2 tokens conocidos x 3 días; el raro no aparece
    assert tabla.filter(pl.col("direccion") == CBBTC)["precio"].to_list() == [
        84_000.0,
        84_001.0,
        84_002.0,
    ]
    assert tabla["dia"].min() == D0


def test_el_precio_de_justo_antes_de_medianoche_es_el_del_dia_siguiente() -> None:
    """Así llegaba el euro (EURC): unos días, minutos antes de las 00:00; otros, después."""
    desfases = [0, -10, 179, -500]
    puntos = [
        {"timestamp": T0 + i * DIA + s, "price": 1.1 + i / 100} for i, s in enumerate(desfases)
    ]
    cuerpo = {"coins": {f"base:{USDC}": {"confidence": 0.99, "prices": puntos}}}
    cliente = precios.ClienteDefiLlama(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=cuerpo))
    )
    tabla = precios.precios_diarios([USDC], D0, 4, cliente=cliente)
    assert tabla["dia"].to_list() == [date(2026, 9, d) for d in (26, 27, 28, 29)]
    assert tabla["precio"].to_list() == pytest.approx([1.10, 1.11, 1.12, 1.13])


def test_si_un_dia_tiene_dos_precios_vale_el_mas_cercano_a_las_00() -> None:
    puntos = [{"timestamp": T0 + s, "price": float(s)} for s in (3_000, -60, 7_000)]
    cuerpo = {"coins": {f"base:{USDC}": {"confidence": 0.99, "prices": puntos}}}
    cliente = precios.ClienteDefiLlama(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=cuerpo))
    )
    assert precios.precios_diarios([USDC], D0, 1, cliente=cliente)["precio"].to_list() == [-60.0]


@pytest.mark.parametrize(
    "fallo",
    [
        httpx.Response(429),
        httpx.Response(502),
        httpx.Response(200, text="<html>En obras</html>"),
        httpx.Response(200, json={}),
        httpx.ReadTimeout("lento"),
    ],
)
def test_reintenta_los_fallos_pasajeros(fallo: httpx.Response | Exception) -> None:
    cliente, esperas = servidor([], [fallo, fallo])
    assert precios.precios_diarios([USDC], D0, 3, cliente=cliente).height > 0
    assert esperas == [1.0, 2.0]


def test_se_rinde_si_no_contesta() -> None:
    cliente, esperas = servidor([], [httpx.ConnectError("sin red")] * 6)
    with pytest.raises(RuntimeError, match="no contesta"):
        precios.precios_actuales([USDC], cliente=cliente)
    assert len(esperas) == 5


def test_con_plazo_se_comprueba_antes_de_cada_intento() -> None:
    pedidas: list[str] = []
    comprobadas: list[tuple[int, int]] = []
    cliente, esperas = servidor(pedidas, [httpx.Response(429)] * 4)

    def comprobar() -> None:
        # Peticiones y esperas hechas: se mira después de esperar, justo antes de pedir
        comprobadas.append((len(pedidas), len(esperas)))
        if len(comprobadas) > 2:
            raise RuntimeError("se acabó el plazo")

    with pytest.raises(RuntimeError, match="plazo"):
        precios.precios_actuales([USDC], cliente=cliente.con_plazo(comprobar))
    assert (comprobadas, len(pedidas)) == ([(0, 0), (1, 1), (2, 2)], 2)
    assert precios.precios_actuales([USDC], cliente=cliente)  # el original sigue sin plazo


def test_ninguna_peticion_pasa_de_500_datos() -> None:
    """DefiLlama responde 400 si tokens x días > 500: con 63 días caben 7 tokens."""
    pedidas: list[str] = []
    cliente, _ = servidor(pedidas)
    tokens = [f"0x{i:040x}" for i in range(20)]
    precios.precios_diarios(tokens, D0, 63, lote=20, cliente=cliente)
    por_peticion = [ruta.count("base:") for ruta in pedidas]
    assert por_peticion == [7, 7, 6]
    assert max(por_peticion) * 63 <= precios.MAX_PUNTOS


def test_error_de_defillama_muestra_su_mensaje() -> None:
    cliente, esperas = servidor([], [httpx.Response(400, json={"message": "demasiado"})])
    with pytest.raises(RuntimeError, match="demasiado"):
        precios.precios_diarios([USDC], D0, 3, cliente=cliente)
    assert esperas == []  # la petición está mal: repetirla no sirve de nada


def test_precios_actuales() -> None:
    pedidas: list[str] = []
    cliente, _ = servidor(pedidas)
    assert precios.precios_actuales([CBBTC, USDC, RARO], lote=2, cliente=cliente) == {
        USDC: precios.Precio(1.0, 0.99),
        CBBTC: precios.Precio(84_000.0, 0.99),
    }
    assert len(pedidas) == 2


def historicos(
    puntos: dict[str, list[dict[str, object]]], pedidas: list[httpx.URL] | None = None
) -> precios.ClienteDefiLlama:
    """``batchHistorical`` de mentira: de cada token pedido que conoce, sus ``puntos``."""

    def responder(r: httpx.Request) -> httpx.Response:
        if pedidas is not None:
            pedidas.append(r.url)
        pedidos = json.loads(r.url.params["coins"])
        monedas = {c: {"prices": puntos[c[5:]]} for c in pedidos if c[5:] in puntos}
        return httpx.Response(200, json={"coins": monedas})

    return precios.ClienteDefiLlama(transport=httpx.MockTransport(responder))


def punto(segundos: int, price: float, confidence: float = 0.99) -> dict[str, object]:
    return {"timestamp": T0 + segundos, "price": price, "confidence": confidence}


def test_precios_en_una_hora() -> None:
    """Se pregunta por varios momentos a la vez: el dato más cercano a uno puede ser de después."""
    pedidas: list[httpx.URL] = []
    del_usdc = [
        punto(-1_800, 0.9),
        punto(-700, 1.0, 0.9),
        punto(-1_200, 0.95),
        punto(118, 1.1, 0.3),
    ]
    cliente = historicos({USDC: del_usdc, CBBTC: [punto(0, 2.0)]}, pedidas)
    mayusculas = "0x" + CBBTC[2:].upper()
    assert precios.precios_en([mayusculas, USDC, RARO], T0, lote=2, cliente=cliente) == {
        USDC: precios.Precio(1.0, 0.9),  # el último que no es posterior, con su confianza
        CBBTC: precios.Precio(2.0, 0.99),
    }
    assert [url.path for url in pedidas] == ["/batchHistorical"] * 2
    preguntas = [json.loads(url.params["coins"]) for url in pedidas]
    momentos = [T0 - s for s in (3_000, 2_400, 1_800, 1_200, 600, 300, 60, 0)]
    assert [list(p) for p in preguntas] == [[f"base:{RARO}", f"base:{USDC}"], [f"base:{CBBTC}"]]
    assert all(m == momentos for p in preguntas for m in p.values())


def test_ni_precios_posteriores_ni_viejos() -> None:
    """Sin hora no valen; sin confianza, valen como poco fiables."""
    sueltos = {"0x01": 1, "0x02": 0, "0x03": -3_600, "0x04": -3_601}
    puntos = {token: [punto(s, 2.0)] for token, s in sueltos.items()}
    puntos["0x05"] = [{"price": 2.0}]
    puntos["0x06"] = [{"timestamp": T0, "price": 2.0}]
    assert precios.precios_en(puntos, T0, cliente=historicos(puntos)) == {
        "0x02": precios.Precio(2.0, 0.99),
        "0x03": precios.Precio(2.0, 0.99),
        "0x06": precios.Precio(2.0, 0.0),
    }


def test_con_mas_margen_vale_el_de_la_vispera_pero_nunca_el_de_despues() -> None:
    """El caso real de wsuperOETHb: un dato 55 minutos después y otro 11 horas antes."""
    pedidas: list[httpx.URL] = []
    cliente = historicos({RARO: [punto(3_300, 9.0), punto(-39_600, 2.0)]}, pedidas)
    assert precios.precios_en([RARO], T0, cliente=cliente) == {}
    con_margen = precios.precios_en(
        [RARO], T0, cliente=cliente, antiguedad=39_600, momentos=(43_200, 0)
    )
    assert con_margen == {RARO: precios.Precio(2.0, 0.99)}
    assert json.loads(pedidas[-1].params["coins"]) == {f"base:{RARO}": [T0 - 43_200, T0]}


def test_un_precio_que_no_es_positivo_no_sale() -> None:
    """``1e999`` en JSON se lee como infinito. Si el último no vale, sirve el anterior."""
    valores = {USDC: "0", CBBTC: "-1", RARO: "1e999"}
    cuerpo = ",".join(
        f'"base:{d}": {{"prices": [{{"price": {p}, "timestamp": {T0}}},'
        f' {{"price": 3, "timestamp": {T0 - 60 if d == RARO else T0 - 9_000}}}]}}'
        for d, p in valores.items()
    )
    cliente = precios.ClienteDefiLlama(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, text=f'{{"coins": {{{cuerpo}}}}}')
        )
    )
    assert precios.precios_en(valores, T0, cliente=cliente) == {RARO: precios.Precio(3.0, 0.0)}


def test_un_dato_mal_formado_se_salta_sin_tumbar_los_demas() -> None:
    puntos: dict[str, list[dict[str, object]]] = {
        "0x01": [{"timestamp": None, "price": 1.0}, {"timestamp": T0, "price": None}, {"price": 1}],
        "0x02": [{"timestamp": T0, "price": "n/a"}, punto(-60, 5.0)],
        "0x03": [{"timestamp": T0, "price": 2.0, "confidence": None}],
    }
    monedas: dict[str, object] = {f"base:{d}": {"prices": p} for d, p in puntos.items()}
    monedas["base:0x04"] = {}
    monedas["base:0x05"] = {"prices": None}
    cliente = precios.ClienteDefiLlama(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"coins": monedas}))
    )
    assert precios.precios_en(puntos, T0, cliente=cliente) == {
        "0x02": precios.Precio(5.0, 0.99),
        "0x03": precios.Precio(2.0, 0.0),
    }


def test_con_muchos_tokens_la_url_no_pasa_de_lo_que_admite_defillama() -> None:
    pedidas: list[httpx.URL] = []
    tokens = [f"0x{i:040x}" for i in range(120)]
    precios.precios_en(tokens, T0, cliente=historicos({}, pedidas))
    assert len(pedidas) == 3
    assert max(len(str(url)) for url in pedidas) <= 9_000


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


def test_un_precio_poco_fiable_no_se_usa() -> None:
    dudosos = PRECIOS.with_columns(confianza=pl.lit(0.5))
    liq = pl.DataFrame(
        {
            "ts": [T0 + 10],
            "market_id": ["0xm1"],
            "repaid_assets": ["8600000000"],
            "seized_assets": ["11250000"],
            "bad_debt_assets": ["0"],
        }
    )
    v = valoracion.valorar_morpho(liq, MERCADOS, TOKENS, dudosos)
    assert v.select("repaid_usd", "seized_usd", "bad_debt_usd").row(0) == (None, None, None)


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
