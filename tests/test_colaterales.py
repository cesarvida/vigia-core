"""Tests de qué garantías respaldan más deuda en cada trimestre."""

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest
import test_aave_posiciones as de_aave
import test_morpho_posiciones as de_morpho
from ayudas import guion, nodo_por_bloque, palabra

from vigia import colaterales as C
from vigia import precios
from vigia.bd import Conexion
from vigia.indexer import aave_posiciones, fiabilidad, morpho_posiciones
from vigia.precios import Precio
from vigia.tokens import Token

USDC = "0x" + "c0" * 20
CBBTC = "0x" + "b0" * 20
WETH = "0x" + "e0" * 20
PT = "0x" + "9f" * 20
FALSO = "0x" + "ff" * 20
ANA = "a1" * 20
LUIS = "b2" * 20
CUANDO = datetime(2025, 3, 1, tzinfo=UTC)


def cortes_en(*bloques: int) -> list[C.Corte]:
    return [C.Corte(CUANDO + timedelta(days=i), b) for i, b in enumerate(bloques)]


# ------------------------------------------------------------------------------------- cortes


def test_dos_cortes_al_mes_sin_pasarse() -> None:
    lista = C.momentos(date(2025, 12, 10), datetime(2026, 2, 16, tzinfo=UTC))
    assert [(m.month, m.day) for m in lista] == [(12, 16), (1, 1), (1, 16), (2, 1), (2, 16)]
    assert all(m.tzinfo is UTC and m.hour == 0 for m in lista)
    un_segundo_antes = datetime(2026, 2, 15, 23, 59, 59, tzinfo=UTC)
    assert C.momentos(date(2025, 12, 10), un_segundo_antes) == lista[:-1]
    assert C.momentos(date(2025, 12, 10), lista[3]) == lista[:4]  # justo el día 1


def test_el_corte_es_el_ultimo_bloque_antes_del_momento(con: Conexion) -> None:
    """Lo que pasa justo a las 00:00:00 ya es del día siguiente."""
    for bloque in (10, 11, 12, 20):
        de_aave.indices(con, bloque, 1, 1)
    del_bloque_12 = datetime.fromtimestamp(de_aave.INICIO + 24, UTC)
    final = datetime.fromtimestamp(de_aave.INICIO + 40, UTC) + C.RETRASO_MAXIMO
    assert [c.bloque for c in C.leer_cortes(con, [del_bloque_12, final])] == [11, 20]
    # Ni con la ingesta atrasada (hay eventos en el tramo, pero de hace demasiado) ni sin nada
    for tarde in ([final + timedelta(seconds=1)], [final, final + timedelta(days=1)]):
        with pytest.raises(ValueError, match="No hay eventos"):
            C.leer_cortes(con, tarde)


# ------------------------------------------------------------------------------------- Morpho


def test_morpho_en_cada_corte_como_sumando_todo(con: Conexion) -> None:
    """Leer una vez para todos los cortes da lo mismo que reconstruir cada uno por separado."""
    de_morpho.historia(con)
    mercado = "0x" + de_morpho.MERCADO.hex()
    con.execute(
        "INSERT INTO markets (protocol, market_id, loan_token, collateral_token)"
        " VALUES ('morpho', %s, %s, %s)",
        (mercado, USDC, WETH),
    )
    bloques = (1, 2, 3, 5, 6)
    leido = {c.bloque: list(m) for c, m in C.leer_morpho(con, cortes_en(*bloques))}
    assert leido[1] == []  # solo garantía: sin deuda, no hay nada que contar
    for bloque in bloques[1:]:
        deuda = morpho_posiciones.deudas(con, bloque)[de_morpho.MERCADO].activos
        garantia = sum(p.garantia for p in morpho_posiciones.posiciones(con, bloque))
        assert leido[bloque] == [C.MercadoMorpho(mercado, USDC, WETH, deuda, garantia)]


TOKENS = {
    USDC: Token(USDC, "USDC", 6, 10**16),
    CBBTC: Token(CBBTC, "cbBTC", 8, 10**13),
    PT: Token(PT, "PT-LBTC-29MAY2025", 8, 10**12),
    FALSO: Token(FALSO, "GMORPHO", 18, 10**40),
}


def dados(tabla: Mapping[str, Precio]) -> Callable[[Iterable[str]], dict[str, Precio]]:
    return lambda direcciones: {d: tabla[d] for d in direcciones if d in tabla}


def tokens_dados(direcciones: Iterable[str]) -> dict[str, Token]:
    return {d: TOKENS[d] for d in direcciones}


def en_usdc(n: int, colateral: str, dolares: int, garantia: int) -> C.MercadoMorpho:
    return C.MercadoMorpho(f"0x{n}", USDC, colateral, dolares * 10**6, garantia)


DE_ENTONCES = {USDC: Precio(1.0, 0.99), CBBTC: Precio(90_000.0, 0.99), PT: Precio(85_000.0, 0.9)}


def test_solo_cuentan_los_mercados_de_fiar_en_su_fecha() -> None:
    """Un PT que ya venció cuenta si entonces tenía precio. Un token inventado, nunca."""
    mercados = [
        en_usdc(1, CBBTC, 60_000, 10**8),
        en_usdc(2, CBBTC, 30_000, 10**8),
        en_usdc(3, PT, 50_000, 10**8),
        en_usdc(4, FALSO, 9_000_000_000, 10**30),
        en_usdc(5, CBBTC, 95_000, 10**8),  # debe más de lo que tiene
    ]
    total, descartes = C.filtrar_morpho(mercados, dados(DE_ENTONCES), tokens_dados)
    assert total == {CBBTC: 90_000.0, PT: 50_000.0}
    assert {d.mercado.id: d.motivo for d in descartes} == {
        "0x4": fiabilidad.SIN_PRECIO,
        "0x5": fiabilidad.EN_QUIEBRA,
    }
    assert {d.usd for d in descartes} == {9e9, 95_000.0}


def test_lo_prestado_tambien_necesita_un_precio_fiable() -> None:
    otro = C.MercadoMorpho("0x2", CBBTC, USDC, 10**8, 10**12)
    poco_fiable = DE_ENTONCES | {USDC: Precio(1.0, 0.79)}
    for tabla in (poco_fiable, {CBBTC: DE_ENTONCES[CBBTC]}):
        _, descartes = C.filtrar_morpho(
            [en_usdc(1, CBBTC, 60_000, 10**8), otro], dados(tabla), tokens_dados
        )
        assert [(d.mercado.id, d.motivo, d.usd) for d in descartes] == [
            ("0x1", C.PRESTADO_SIN_PRECIO, 0.0),
            ("0x2", fiabilidad.SIN_PRECIO, 90_000.0),
        ]


def test_un_token_prestado_sin_decimales_no_pasa_por_diminuto() -> None:
    sin_decimales = {USDC: Token(USDC, "USDC", None, 1), CBBTC: TOKENS[CBBTC]}
    total, [descarte] = C.filtrar_morpho(
        [en_usdc(1, CBBTC, 60_000, 10**8)],
        dados(DE_ENTONCES),
        lambda direcciones: {d: sin_decimales[d] for d in direcciones},
    )
    assert (total, descarte.motivo) == ({}, fiabilidad.TOKEN_RARO)


def test_si_no_hay_ningun_precio_da_error() -> None:
    """DefiLlama a veces contesta sin nada: ese corte contaría como si no hubiera deuda."""
    with pytest.raises(RuntimeError, match="ningún token prestado"):
        C.filtrar_morpho([en_usdc(1, CBBTC, 60_000, 10**8)], dados({}), tokens_dados)
    assert C.filtrar_morpho([], dados({}), tokens_dados) == ({}, [])


def test_no_se_pregunta_por_las_garantias_de_mercados_diminutos() -> None:
    pedidos: list[str] = []

    def precio_de(direcciones: Iterable[str]) -> dict[str, Precio]:
        lista = list(direcciones)
        pedidos.extend(lista)
        return dados(DE_ENTONCES)(lista)

    mercados = [en_usdc(1, PT, 9_999, 10**8), en_usdc(2, CBBTC, 10_000, 10**8)]
    total, _ = C.filtrar_morpho(mercados, precio_de, tokens_dados)
    assert total == {CBBTC: 10_000.0}
    assert sorted(pedidos) == [CBBTC, USDC]


# --------------------------------------------------------------------------------------- Aave


@pytest.mark.parametrize(
    "bloques", [(1, 2, 3, 4, 5, 2_000_000), (3, 1_000, 2_000, 2_000_000), (5,)]
)
def test_aave_en_cada_corte_como_sumando_todo(con: Conexion, bloques: tuple[int, ...]) -> None:
    de_aave.historia(con)
    # Luis deposita sin usarlo como garantía: nunca ha tocado ese interruptor
    suyo = {"reserve": de_aave.ACTIVO, "user": de_aave.LUIS, "onBehalfOf": de_aave.LUIS}
    de_aave.insertar(con, "Supply", 2, amount=40, **suyo)
    de_aave.insertar(con, "Borrow", 2, amount=7, **suyo)
    vistos = []
    for corte, tabla in C.leer_aave(con, cortes_en(*bloques)):
        vistos.append(corte.bloque)
        leido = {
            (f["activo"], f["usuario"]): (f["depositado"], f["deuda"], f["garantia"])
            for f in tabla.iter_rows(named=True)
        }
        # La tesorería tiene saldo, pero nunca ha pedido prestado: no sale
        assert leido == {
            (p.activo.hex(), p.direccion.hex()): (p.depositado, p.deuda, p.garantia)
            for p in aave_posiciones.posiciones(con, corte.bloque)
            if p.direccion in (de_aave.ANA, de_aave.LUIS)
        }
    assert vistos == list(bloques)


def posiciones(*filas: tuple[str, str, float, float, bool]) -> pl.DataFrame:
    esquema = ["activo", "usuario", "depositado", "deuda", "garantia"]
    return pl.DataFrame(list(filas), schema=esquema, orient="row")


VALORES = pl.DataFrame(
    {
        "activo": ["e0", "b0", "c0"],
        "por_deposito": [2_000.0, 1e5, 1.0],
        "por_deuda": [0.0, 0.0, 2.0],
    }
)


def test_la_deuda_se_reparte_segun_lo_que_vale_cada_garantia() -> None:
    """Ana debe 100 $, con 300 $ en WETH y 100 $ en cbBTC: 75 $ a uno y 25 $ al otro."""
    tabla = posiciones(
        ("e0", ANA, 0.15, 0.0, True),
        ("b0", ANA, 0.001, 0.0, True),
        ("c0", ANA, 500.0, 50.0, False),  # depositado, pero sin usarlo como garantía
        ("e0", LUIS, 1.0, 0.0, True),
        ("c0", LUIS, 0.0, 10.0, False),
    )
    reparto = C.repartir(tabla, VALORES)
    assert reparto == pytest.approx({"0xe0": 75.0 + 20.0, "0xb0": 25.0, "": 0.0})


def test_la_deuda_sin_garantia_no_se_le_carga_a_nadie() -> None:
    tabla = posiciones(
        ("c0", ANA, 0.0, 50.0, False),
        ("e0", ANA, 1e-13, 0.0, True),  # restos de restar decimales
        ("b0", ANA, -1e-13, 0.0, True),
    )
    assert C.repartir(tabla, VALORES) == pytest.approx({"": 100.0})


def test_los_restos_negativos_no_cuentan() -> None:
    """Al restar decimales, un saldo que era 0 puede quedar un pelo por debajo."""
    tabla = posiciones(
        ("c0", ANA, 0.0, 50.0, False), ("e0", ANA, 1.0, 0.0, True), ("b0", ANA, -1e-3, 0.0, True)
    )
    assert C.repartir(tabla, VALORES) == pytest.approx({"0xe0": 100.0, "": 0.0})


def test_un_activo_sin_valor_conocido_da_error() -> None:
    """Contarlo como 0 repartiría mal sin que se notara."""
    with pytest.raises(ValueError, match="zz"):
        C.repartir(posiciones(("zz", ANA, 1.0, 0.0, True)), VALORES)


def test_valores_de_aave() -> None:
    """Un WETH a 2.000 $: índice de depósito 1,1 y de deuda 1,2, leídos en el bloque del corte."""
    oraculo = "0c" * 20

    def contratos(bloque: int, contrato: str, datos: str) -> str:
        assert bloque == 77
        ray = aave_posiciones.RAY
        respuestas: dict[str, int | str] = {
            aave_posiciones.INDICE_LIQUIDEZ: 11 * ray // 10,
            aave_posiciones.INDICE_DEUDA: 12 * ray // 10,
            aave_posiciones.PROVEEDOR: oraculo,
            aave_posiciones.ORACULO: oraculo,
            aave_posiciones.PRECIO: 2_000 * 10**8,
        }
        return "0x" + palabra(respuestas[datos[:10]])

    tabla = C.valores_aave(nodo_por_bloque(contratos), [WETH[2:]], {WETH: 18}, 77)
    [(activo, deposito, deuda)] = tabla.iter_rows()
    assert activo == WETH[2:]
    assert (deposito * 1e18 * 1e27, deuda * 1e18 * 1e27) == pytest.approx((2_200e27, 2_400e27))


# ------------------------------------------------------------------------------- clasificación


def test_clasifica_por_la_media_de_todos_los_cortes() -> None:
    """Lo que no sale en un corte debía 0: un colateral que duró un día no adelanta a nadie."""
    enero, marzo, abril = (datetime(2025, m, 1, tzinfo=UTC) for m in (1, 3, 4))
    filas = [
        (enero, "morpho", CBBTC, 10.0),
        (enero, "aave", CBBTC, 20.0),
        (marzo, "morpho", CBBTC, 30.0),
        (enero, "aave", WETH, 5.0),
        (marzo, "aave", WETH, 15.0),
        (enero, "morpho", PT, 50.0),  # media, 25: más que WETH, menos que cbBTC
        (abril, "morpho", WETH, 1.0),
    ]
    tabla = C.clasificar(pl.DataFrame(filas, schema=C.ESQUEMA, orient="row"), cuantos=2)
    columnas = ("trimestre", "puesto", "colateral", "usd", "aave", "maximo", "cortes")
    assert tabla.select(columnas).rows() == [
        ("2025T1", 1, CBBTC, 30.0, 10.0, 30.0, 2),
        ("2025T1", 2, PT, 25.0, 0.0, 50.0, 2),
        ("2025T2", 1, WETH, 1.0, 0.0, 1.0, 1),
    ]
    assert tabla["parte"].to_list() == pytest.approx([30 / 65, 25 / 65, 1.0])


def test_los_descartes_se_agrupan_por_colateral() -> None:
    """Cien copias de un token inventado no pueden tapar un descarte que sí importa."""
    marzo, abril = datetime(2025, 3, 1, tzinfo=UTC), datetime(2025, 4, 1, tzinfo=UTC)
    filas = [
        (marzo, "0x1", FALSO, USDC, fiabilidad.SIN_PRECIO, 40.0),
        (marzo, "0x2", FALSO, USDC, fiabilidad.IMPOSIBLE, 50.0),
        (abril, "0x1", FALSO, USDC, fiabilidad.SIN_PRECIO, 60.0),
        (abril, "0x3", PT, USDC, fiabilidad.SIN_PRECIO, 70.0),
    ]
    resumen = C.resumir_descartes(pl.DataFrame(filas, schema=C.ESQUEMA_DESCARTES, orient="row"))
    assert resumen.select("colateral", "maximo", "cortes", "mercados", "motivos").rows() == [
        (FALSO, 90.0, 2, 2, "cantidades imposibles, sin precio fiable"),
        (PT, 70.0, 1, 1, "sin precio fiable"),
    ]


def test_un_token_que_tuvo_precio_en_otro_corte_no_se_pierde() -> None:
    """El inventado sigue fuera, y tampoco vuelve un mercado en quiebra."""
    marzo, abril = datetime(2025, 3, 1, tzinfo=UTC), datetime(2025, 4, 1, tzinfo=UTC)
    deudas = [(marzo, "morpho", PT, 1.0), (marzo, "aave", PT, 2.0), (abril, "morpho", PT, 4.0)]
    descartes = [
        (marzo, "0x1", PT, USDC, fiabilidad.SIN_PRECIO, 10.0),
        (marzo, "0x2", PT, USDC, fiabilidad.SIN_PRECIO, 20.0),
        (abril, "0x3", PT, USDC, fiabilidad.EN_QUIEBRA, 40.0),
        (abril, "0x4", FALSO, USDC, fiabilidad.SIN_PRECIO, 80.0),
    ]
    total, quedan = C.rescatar(
        pl.DataFrame(deudas, schema=C.ESQUEMA, orient="row"),
        pl.DataFrame(descartes, schema=C.ESQUEMA_DESCARTES, orient="row"),
    )
    assert set(total.select("corte", "protocolo", "colateral", "usd").rows()) == {
        (marzo, "morpho", PT, 31.0),
        (marzo, "aave", PT, 2.0),
        (abril, "morpho", PT, 4.0),
    }
    assert quedan["mercado"].to_list() == ["0x3", "0x4"]


def test_el_repaso_ensena_primero_lo_que_podria_ser_un_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Un prestado con precio en abril y no en marzo sale, aunque hoy no lo conozca nadie."""
    marzo, abril = datetime(2025, 3, 1, tzinfo=UTC), datetime(2025, 4, 1, tzinfo=UTC)
    monkeypatch.setattr(precios, "precios_actuales", lambda _: {})
    filas = [
        (marzo, "0x1", CBBTC, WETH, C.PRESTADO_SIN_PRECIO, 0.0),
        (abril, "0x1", CBBTC, WETH, fiabilidad.EN_QUIEBRA, 5e6),
        (abril, "0x2", FALSO, USDC, fiabilidad.SIN_PRECIO, 9e9),
        (abril, "0x3", FALSO, PT, C.PRESTADO_SIN_PRECIO, 0.0),
    ]
    nombres = {WETH: "WETH", CBBTC: "cbBTC", FALSO: "GMORPHO", PT: "PT"}
    tabla = pl.DataFrame(filas, schema=C.ESQUEMA_DESCARTES, orient="row")
    guion("colaterales").ver_descartes(tabla, {CBBTC}, nombres)
    prestados, conocidos, desconocidos = capsys.readouterr().out.strip().split("\n\n")
    assert prestados.splitlines()[1:] == [f"  {'WETH':<24} en 1 cortes"]
    assert "cbBTC" in conocidos and "GMORPHO" not in conocidos
    assert "GMORPHO" in desconocidos and "cbBTC" not in desconocidos
