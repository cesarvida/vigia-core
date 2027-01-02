"""Los escenarios: qué token cae en cada uno, cuánto, y qué ve el oráculo."""

from vigia import escenarios as E
from vigia.cartera import Mercado
from vigia.risk.salud import ESCALA_ORACULO_MORPHO, WAD


def token(direccion: str) -> bytes:
    return bytes.fromhex(direccion)


CBBTC, LBTC = (token(t) for t in E.VOLATILES["BTC"][:2])
WETH, CBETH, WSTETH = (token(t) for t in E.VOLATILES["ETH"][:3])
ZEC = token(E.VOLATILES["ZEC"][0])
USDE, USDC = token(E.ESTABLES["USDe"]), token(E.MONEDAS["USDC"])
RARO = b"\x99" * 20
GARANTIAS = {CBBTC, WETH, WSTETH, USDE, USDC, RARO}


def mercado(garantia: bytes, prestado: bytes, lltv: int, deuda: int) -> Mercado:
    """1.000.000 de garantía que vale lo mismo que lo prestado, sin decimales y a 1 $."""
    return Mercado(
        b"", "", garantia, prestado, [(1_000_000, deuda)], ESCALA_ORACULO_MORPHO,
        lltv * WAD // 1_000, 0, 1.0, "",
    )  # fmt: skip


def test_cada_token_esta_en_una_sola_lista_y_bien_escrito() -> None:
    """Repetido, su caída dependería del orden; con una mayúscula o un 0x, no se encontraría."""
    todos = [t for familia in E.VOLATILES.values() for t in familia]
    todos += [*E.ESTABLES.values(), *E.MONEDAS.values()]
    assert len(todos) == len(set(todos))
    assert all(len(token(t)) == 20 and t == t.lower() for t in todos)
    assert E.HISTORICO.keys() == E.VOLATILES.keys()


def test_el_historico_mueve_cada_familia_lo_suyo() -> None:
    e = E.historico(GARANTIAS)
    assert (e.tipo, e.real) == ("histórico", None)
    assert e.cambios[CBBTC] == e.cambios[LBTC] == -3_056
    assert e.cambios[WETH] == e.cambios[CBETH] == e.cambios[WSTETH] == -2_342
    assert e.cambios[ZEC] == 421  # subió
    assert USDE not in e.cambios
    assert USDC not in e.cambios
    assert e.cambios[RARO] == min(E.HISTORICO.values())  # por prudencia, lo que más cayó


def test_caen_todas_las_volatiles_y_las_que_no_se_conocen() -> None:
    e = E.todas_las_volatiles(GARANTIAS, -2_000)
    assert set(e.cambios.values()) == {-2_000}
    assert {CBBTC, WETH, CBETH, ZEC, RARO} <= e.cambios.keys()
    assert not {USDE, USDC} & e.cambios.keys()
    assert (e.tipo, e.real) == ("hipotético", None)


def test_cada_familia_cae_sola() -> None:
    casos = E.solo_una(-2_000)
    assert len(casos) == len(E.VOLATILES)
    eth = next(e for e in casos if e.nombre == "Solo ETH")
    assert eth.cambios == dict.fromkeys(map(token, E.VOLATILES["ETH"]), -2_000)
    assert eth.real is None
    assert sum(len(e.cambios) for e in casos) == sum(map(len, E.VOLATILES.values()))


def test_lo_que_el_oraculo_no_ve() -> None:
    casos = {e.nombre: e for e in E.sin_que_se_vea(-2_000)}
    assert len(casos) == len(E.ESTABLES) + 2
    assert all(e.cambios == {} for e in casos.values())
    assert casos["USDe sin paridad"].real == {USDE: -2_000}
    assert casos["cbBTC, separado de BTC"].real == {CBBTC: -2_000}  # LBTC no se mueve
    staking = casos["Staking, separado de ETH"].real
    assert staking is not None
    assert staking[CBETH] == staking[WSTETH] == -2_000
    assert WETH not in staking


def test_sin_clasificar() -> None:
    assert E.sin_clasificar(GARANTIAS) == {RARO}


def test_una_moneda_que_tambien_es_garantia_no_se_mueve() -> None:
    """Si jEUR cayera, quien lo debe parecería más seguro."""
    jeur = token(E.MONEDAS["jEUR"])
    m = mercado(WETH, jeur, 860, 700_000)
    garantias = GARANTIAS | {jeur}
    for e in (E.todas_las_volatiles(garantias, -3_000), E.historico(garantias)):
        r = m.estres(e.cambios)
        assert (r.deuda, r.en_riesgo) == (700_000, 700_000)


def test_eth_en_staking_contra_eth_solo_sufre_si_se_separan() -> None:
    """wstETH/WETH al 94,5 %, debiendo el 92 %: si cae ETH, caen la garantía y la deuda."""
    m = mercado(WSTETH, WETH, 945, 920_000)
    assert m.uniforme(-1_000).en_riesgo == 920_000
    r = m.estres(E.todas_las_volatiles(GARANTIAS, -1_000).cambios)
    assert (r.deuda, r.en_riesgo) == (828_000, 0)
    [e] = [x for x in E.sin_que_se_vea(-1_000) if x.nombre == "Staking, separado de ETH"]
    r = m.estres(e.cambios, e.real)
    assert (r.deuda, r.en_riesgo) == (920_000, 0)
    assert r.incobrable == m.uniforme(-1_000).incobrable > 0


def test_una_estable_solo_pierde_si_pierde_su_paridad() -> None:
    """USDe/USDC al 91,5 %, debiendo el 90 %. A 0,80 se cobran 800.000 · 0,9745 = 779.600.

    El contrato redondea hacia arriba lo que cobra: 779.601.
    """
    m = mercado(USDE, USDC, 915, 900_000)
    assert m.estres(E.todas_las_volatiles(GARANTIAS, -2_000).cambios) == m.hoy
    assert m.estres(E.historico(GARANTIAS).cambios) == m.hoy
    [e] = [x for x in E.sin_que_se_vea(-2_000) if x.nombre == "USDe sin paridad"]
    r = m.estres(e.cambios, e.real)
    assert (r.deuda, r.en_riesgo, r.incobrable) == (900_000, 0, 120_399)
    assert m.uniforme(-2_000).incobrable == r.incobrable  # la misma pérdida, pero a la vista
