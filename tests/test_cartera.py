"""La cartera entera, leída de la base de datos de prueba y del nodo falso de las fotos."""

import re
from dataclasses import replace

import pytest
import test_fotografiar as tf
from ayudas import guion, palabra
from psycopg import errors

from vigia import cartera, progreso
from vigia.bd import Conexion
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import fotografiar
from vigia.indexer import morpho_posiciones as MP

USDC, WETH, RARO = (bytes.fromhex(x[2:]) for x in (tf.USDC, tf.WETH, tf.RARO))


def leer(con: Conexion) -> cartera.Cartera:
    return cartera.leer(con, tf.nodo(tf.contratos()), tf.defillama())


def mercado(*posiciones: tuple[int, int]) -> cartera.Mercado:
    """WETH/USDC al 86 %, con el WETH a 2.000 USDC y el USDC a 0,5 $."""
    nombre, precio = "WETH/USDC", tf.PRECIO_WETH
    return cartera.Mercado(tf.M_OK, nombre, WETH, USDC, posiciones, precio, tf.LLTV, 6, 0.5)


# ------------------------------------------------------------------------------ un mercado, sin BD


def test_un_mercado_en_dolares() -> None:
    """Con 1 WETH, el límite son 1.720 USDC: el primero aguanta y el segundo ya está en riesgo."""
    m = mercado((10**18, 1_000 * 10**6), (10**18, 1_800 * 10**6))
    hoy = m.estres({})
    assert (hoy.deuda, hoy.en_riesgo, hoy.incobrable) == (1_400.0, 900.0, 0.0)
    assert m.deuda == 1_400.0


def test_cae_la_garantia() -> None:
    """A 800 USDC, el LIF (1/0,958) recupera 766,4 de los 1.000: quedan 233,6 sin cobrar."""
    r = mercado((10**18, 1_000 * 10**6)).estres({WETH: -6_000})
    assert (r.deuda, r.en_riesgo) == (500.0, 500.0)
    assert r.incobrable == pytest.approx(233.6 * 0.5)


def test_cae_lo_prestado() -> None:
    """La deuda vale menos dólares y pesa menos frente a la garantía."""
    justo = mercado((10**18, 1_800 * 10**6))  # en riesgo hoy: el límite son 1.720
    r = justo.estres({USDC: -1_000})
    assert r.deuda == pytest.approx(810.0)
    assert (r.en_riesgo, r.incobrable) == (0.0, 0.0)


def test_lo_prestado_sube() -> None:
    """Como si la garantía cayera: 2.000 / 1,25 = 1.600 USDC, y el límite baja a 1.376."""
    r = mercado((10**18, 1_400 * 10**6), (10**18, 1_300 * 10**6)).estres({USDC: 2_500})
    assert r.deuda == pytest.approx(2_700 * 0.625)
    assert r.en_riesgo == pytest.approx(1_400 * 0.625)


def test_si_caen_los_dos_lo_mismo_el_mercado_no_se_entera() -> None:
    m = mercado((10**18, 1_700 * 10**6))
    assert m.estres({WETH: -5_000, USDC: -5_000}).en_riesgo == 0
    assert m.estres({WETH: -5_000}).en_riesgo > 0


def test_un_token_ajeno_no_cambia_nada() -> None:
    m = mercado((10**18, 1_700 * 10**6))
    assert m.estres({RARO: -9_000}) == m.estres({})


# ------------------------------------------------------------------------------ qué mercados entran


def de_prueba() -> tuple[fotografiar.PosicionesMorpho, fotografiar.DatosMorpho]:
    """Cuatro mercados: dos buenos (el 2 debe más), uno sin oráculo y otro sin dólares."""
    ids = [bytes([n]) * 32 for n in (1, 2, 3, 4)]
    otro = "0x" + "ee" * 20
    prestado = dict(zip(ids, (tf.USDC, tf.USDC, tf.USDC, otro), strict=True))
    partes = {ids[0]: 100, ids[1]: 300, ids[2]: 100, ids[3]: 100}
    posiciones = [MP.Posicion(x, tf.ANA, n * 10**6, 10**18) for x, n in partes.items()]
    posiciones.append(MP.Posicion(ids[2], tf.LUIS, 1, 0))
    params = {x: (b"", "".join((palabra(p), palabra(tf.WETH)))) for x, p in prestado.items()}
    deuda = MP.DeudaMercado(10**12, 10**12)
    return (
        fotografiar.PosicionesMorpho(
            1_000, posiciones, {}, params, prestado, dict.fromkeys(ids, (18, 6))
        ),
        fotografiar.DatosMorpho(
            dict.fromkeys(ids, deuda),
            {**dict.fromkeys(ids, tf.PRECIO_WETH), ids[2]: None},
            dict.fromkeys(ids, tf.LLTV),
            {tf.USDC: 1.0},
            0,
        ),
    )


def test_de_mas_a_menos_deuda_y_contando_lo_que_falta() -> None:
    m, d = de_prueba()
    lista, fuera = cartera.mercados(m, d, {USDC: "USDC"})
    assert [x.id[0] for x in lista] == [2, 1]
    assert [x.deuda for x in lista] == pytest.approx([300, 100], rel=1e-4)
    roto, sin_dolares = fuera
    assert (roto.motivo, roto.posiciones) == ("oráculo roto", 2)
    assert (roto.deuda, roto.usd) == pytest.approx((100, 100), rel=1e-4)  # sus dólares sí se saben
    assert (sin_dolares.nombre, sin_dolares.motivo) == (
        "0x420000/0xeeeeee",
        "sin precio en dólares",
    )
    assert (sin_dolares.posiciones, sin_dolares.usd) == (1, None)
    assert sin_dolares.deuda == pytest.approx(100, rel=1e-4)  # para ver si lo que falta es mucho
    assert lista[0].nombre == "0x420000/USDC"  # sin símbolo, el principio de la dirección
    assert (lista[0].garantia, lista[0].prestado) == (WETH, USDC)


def test_sin_los_decimales_del_prestado_tampoco_hay_dolares() -> None:
    m, d = de_prueba()
    m = replace(m, decimales={x: (18, None) for x in m.decimales})
    lista, fuera = cartera.mercados(m, d, {})
    assert not lista
    assert len(fuera) == 4
    assert all((f.deuda, f.usd) == (None, None) for f in fuera)
    assert sorted(f.motivo for f in fuera) == ["oráculo roto"] + 3 * ["sin decimales"]


# --------------------------------------------------------------------- de la base de datos al dólar


def test_lee_la_cartera_entera(con: Conexion) -> None:
    """Ana debe 1.000 USDC (a 0,999 $) en dos mercados, que entran. El de Luis, sin oráculo, no."""
    tf.historia(con)
    con.execute("UPDATE tokens SET symbol = 'WETH' WHERE address = %s", (tf.WETH,))
    c = leer(con)
    assert (c.bloque_morpho, c.bloque_aave) == (tf.BLOQUE_MORPHO, tf.BLOQUE_AAVE)
    # El mercado de garantía sin decimales sí entra: aquí no hacen falta
    assert {m.id for m in c.mercados} == {tf.M_OK, tf.M_RARO}
    bueno = next(m for m in c.mercados if m.id == tf.M_OK)
    assert (bueno.nombre, bueno.garantia, bueno.prestado) == ("WETH/0x833589", WETH, USDC)
    assert (bueno.precio, bueno.lltv) == (tf.PRECIO_WETH, tf.LLTV)
    assert list(bueno.posiciones) == [(10**18, 1_000 * 10**6)]
    assert bueno.deuda == pytest.approx(999.0)
    assert [(f.motivo, f.posiciones) for f in c.fuera] == [("oráculo roto", 1)]
    assert c.desajustes == 0
    assert c.ts == tf.HORAS[tf.BLOQUE_AAVE]  # la del más antiguo de los dos


def test_avisa_si_la_deuda_no_cuadra_con_el_contrato(con: Conexion) -> None:
    tf.historia(con)
    nodo = tf.nodo(tf.contratos(activos_del_contrato=tf.ACTIVOS + 1))
    assert cartera.leer(con, nodo, tf.defillama()).desajustes == 1


def con_premio(a: cartera.Aave) -> cartera.Aave:
    """Con un 5 % de premio de liquidación: el contrato falso de las fotos no da ninguno."""
    reglas = a.datos.reglas
    liquidacion = {activo: (umbral, 10_500) for activo, (umbral, _) in reglas.liquidacion.items()}
    return replace(a, datos=replace(a.datos, reglas=replace(reglas, liquidacion=liquidacion)))


def test_aave_con_una_caida_por_activo(con: Conexion) -> None:
    """Luis tiene 1 WETH a 2.000 $ con umbral 0,80 y debe 1.000 $: aguanta hasta los 1.250 $."""
    tf.historia(con)
    aave = con_premio(leer(con).aave)
    hoy = aave.estres({})
    assert (hoy.deuda, hoy.en_riesgo, hoy.incobrable) == (1_000.0, 0.0, 0.0)
    assert aave.estres({WETH: -3_700}).en_riesgo == 0
    r = aave.estres({WETH: -6_000})  # a 800 $: se cobran 800 / 1,05 = 761,90 $
    assert r.en_riesgo == 1_000.0
    assert r.incobrable == pytest.approx(238.095238, abs=1e-6)
    r = aave.estres({WETH: -6_000, USDC: -5_000})  # la deuda también cae: 500 $, y 640 de límite
    assert (r.deuda, r.en_riesgo) == (500.0, 0.0)


def test_cada_cuenta_de_aave_responde_con_lo_suyo(con: Conexion) -> None:
    """Luis debe 1.700 $ con un límite de 1.600; a Eva le sobra garantía, pero no es de Luis."""
    tf.historia(con)
    aave = con_premio(leer(con).aave)
    de_luis = [
        replace(p, deuda=1_700 * 10**6) if p.deuda else p for p in aave.cuentas.cuentas[tf.LUIS]
    ]
    de_eva = [
        replace(p, direccion=tf.EVA, depositado=10 * p.depositado)
        for p in aave.cuentas.cuentas[tf.LUIS]
    ]
    cuentas = replace(aave.cuentas, cuentas={tf.LUIS: de_luis, tf.EVA: de_eva})
    r = replace(aave, cuentas=cuentas).estres({})
    assert (r.deuda, r.en_riesgo) == (2_700.0, 1_700.0)


def test_cuadra_con_las_fotos(con: Conexion) -> None:
    """Sin salto, la deuda y la que está en riesgo son las de las fotos del mismo bloque.

    Con intereses pendientes y con los dos ya en riesgo: Ana debe unos 2.000 $ y Luis, 1.700.
    """
    tf.historia(con)
    con.execute("UPDATE aave.position_state SET scaled_debt = 1700000000 WHERE scaled_debt > 0")
    responder = tf.contratos(
        tasa=10**12, actualizado=tf.HORAS[tf.BLOQUE_MORPHO] - 1_000, participaciones=10**15 - 10**6
    )
    c = cartera.leer(con, tf.nodo(responder), tf.defillama())
    fotos = tf.calcular(con, responder, tf.defillama()).fotos
    bueno = next(m for m in c.mercados if m.id == tf.M_OK)
    de_aave = con_premio(c.aave).estres({})
    for mercado_, r in (("0x" + tf.M_OK.hex(), bueno.estres({})), (tf.POOL, de_aave)):
        cifras = [f.cifras for f in fotos if f.mercado == mercado_]
        en_riesgo = sum(x.deuda_usd or 0 for x in cifras if x.hf is not None and x.hf < 1)
        assert r.deuda == pytest.approx(sum(x.deuda_usd or 0 for x in cifras))
        assert r.en_riesgo == pytest.approx(en_riesgo)
        assert r.en_riesgo > 1_600
    assert bueno.deuda == pytest.approx(2_000 * 0.999 * 1.001, rel=1e-5)  # un 0,1 % de intereses


def test_sin_nadie_que_deba(con: Conexion) -> None:
    """Con la ingesta recién empezada no hay cartera, pero tampoco un error."""
    progreso.anotar(con, MP.ESTADO, tf.BLOQUE_MORPHO)
    progreso.anotar(con, AP.ESTADO, tf.BLOQUE_AAVE)
    c = leer(con)
    assert (c.mercados, c.fuera) == ([], [])
    assert c.aave.estres({WETH: -5_000}) == cartera.Resultado(0, 0, 0)


def test_solo_lee(con: Conexion) -> None:
    """Se puede leer con una conexión que no deja escribir."""
    tf.historia(con)
    con.execute("SET TRANSACTION READ ONLY")
    assert leer(con).mercados
    with pytest.raises(errors.ReadOnlySqlTransaction):
        con.execute("DELETE FROM tokens")


# ------------------------------------------------------------------------------------- el programa

estres = guion("estres")
SIN_AAVE = cartera.Aave(
    fotografiar.CuentasAave(900, {}), fotografiar.DatosAave({}, {}, AP.Reglas({}, {}, {}))
)


def lo_que_ensena(
    capsys: pytest.CaptureFixture[str],
    mercados: list[cartera.Mercado],
    fuera: list[cartera.Fuera],
    retraso: int = 1_200,
) -> str:
    estres.ensenar(
        cartera.Cartera(mercados, SIN_AAVE, 1_000, 900, tf.T, fuera, 0), 20, tf.T + retraso
    )
    return capsys.readouterr().out


def test_el_programa_hace_caer_la_garantia(capsys: pytest.CaptureFixture[str]) -> None:
    """1.000 WETH y 1,4 millones de USDC a 0,5 $: aguanta un -10 % y no un -20 % (límite, 1,376)."""
    texto = lo_que_ensena(capsys, [mercado((10**21, 1_400_000 * 10**6))], [])
    [fila] = [x for x in texto.splitlines() if x.startswith("WETH/USDC")]
    celdas = re.findall(r"([\d.]+)/ *([\d.]+)", fila)
    assert [en_riesgo for en_riesgo, _ in celdas] == ["0.00", "0.00", "0.70", "0.70"]
    # La garantía vale 700.000 $ tras caer un 30 %, y el premio se lleva un 4,2 %
    assert [incobrable for _, incobrable in celdas] == ["0.000", "0.000", "0.000", "0.029"]
    assert "el 100.0% de ese total" in texto
    assert "OJO" not in texto


def test_el_programa_dice_cuanto_falta(capsys: pytest.CaptureFixture[str]) -> None:
    """Sin el precio del USDC no queda ningún mercado: no falla, y se ve que falta casi todo."""
    fuera = [
        cartera.Fuera("cbBTC/USDC", "sin precio en dólares", 9, 1e9, None),
        cartera.Fuera("X/Y", "oráculo roto", 2, 50.0, 25.0),
    ]
    texto = lo_que_ensena(capsys, [], fuera)
    assert "sin precio en dólares; 9 con deuda; 1,000,000,000.00 de lo prestado\n" in texto
    assert "oráculo roto; 2 con deuda; 50.00 de lo prestado (25.00 $)" in texto


def test_el_programa_avisa_si_los_datos_son_viejos(capsys: pytest.CaptureFixture[str]) -> None:
    assert "OJO: son de hace 72.0 h" in lo_que_ensena(capsys, [], [], retraso=72 * 3600)


def test_el_programa_entero(con: Conexion, capsys: pytest.CaptureFixture[str]) -> None:
    """Con Aave, con un mercado que no cuadra y enseñando solo el primero."""
    tf.historia(con)
    con.execute("UPDATE aave.position_state SET scaled_debt = 1700000000 WHERE scaled_debt > 0")
    nodo = tf.nodo(tf.contratos(activos_del_contrato=tf.ACTIVOS + 1))
    c = cartera.leer(con, nodo, tf.defillama())
    estres.ensenar(replace(c, aave=con_premio(c.aave)), 1, c.ts)
    texto = capsys.readouterr().out
    assert "1 mercados no cuadran con el contrato" in texto
    assert "Los 1 primeros, el 50.0% de ese total" in texto
    assert "1 cuentas; en riesgo hoy, 1,700 $" in texto
