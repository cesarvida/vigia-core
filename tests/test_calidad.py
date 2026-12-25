"""Tests de los controles de calidad diarios.

El contrato es inventado: lo que guarda en cada bloque está escrito a mano, sin usar el código que
se prueba. Las historias de eventos son las de los tests de posiciones.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime

import pytest
import test_aave_posiciones as ta
import test_fotografiar as tf
import test_morpho_posiciones as tm
from ayudas import nodo_falso, palabra

from vigia import calidad
from vigia.bd import Conexion
from vigia.calidad import Control, Dia
from vigia.indexer import aave, fotografiar
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import morpho as contrato_morpho
from vigia.indexer import morpho_posiciones as MP
from vigia.risk import fotos
from vigia.rpc import Llamada, LlamarLote, Respuesta

HOY = date(2026, 12, 24)


def tramo(antes: int, ultimo: int) -> Dia:
    return Dia(HOY, antes, ultimo)


def nodo(contratos: Callable[[int, str, str], str | None]) -> LlamarLote:
    """Un nodo que guarda el pasado: ``contratos`` recibe también el bloque."""

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        respuestas: list[Respuesta] = []
        for llamada in llamadas:
            bloque = int(llamada[1][1], 16)
            respuestas += nodo_falso(lambda c, d, b=bloque: contratos(b, c, d))([llamada])  # type: ignore[misc]
        return respuestas

    return llamar


def resumen(controles: Sequence[Control]) -> list[bool]:
    return [c.bien for c in controles]


# ------------------------------------------------------------------------------ los bloques del día


def reloj(bloques: Sequence[int]) -> dict[int, int]:
    """Un bloque cada 7 segundos: ninguno cae justo en medianoche."""
    return {b: 1_700_000_000 + 7 * b for b in bloques}


def test_los_dias_no_se_pisan_ni_dejan_huecos() -> None:
    fechas = [date(2023, 11, d) for d in (20, 21, 22)]
    dias = [calidad.dia(reloj, f, 100_000) for f in fechas]
    for d in dias:
        [primero, ultimo] = [
            datetime.fromtimestamp(reloj([b])[b], UTC).date() for b in (d.antes + 1, d.ultimo)
        ]
        assert primero == ultimo == d.fecha
    assert [d.antes for d in dias[1:]] == [d.ultimo for d in dias[:-1]]


def test_un_dia_sin_terminar_no_se_revisa() -> None:
    ultimo = calidad.dia(reloj, date(2023, 11, 20), 100_000).ultimo
    with pytest.raises(ValueError, match="anterior"):
        calidad.dia(reloj, date(2023, 11, 20), ultimo)
    assert calidad.dia(reloj, date(2023, 11, 20), ultimo + 1).ultimo == ultimo


def test_no_mirar_nada_no_es_aprobar() -> None:
    assert not Control("x", 0, []).bien
    assert Control("x", 1, []).bien
    assert not Control("x", 1, ["mal"]).bien


# ------------------------------------------------------------------------------------ Morpho Blue

DEUDA = [
    (0, 0), (0, 0), (700, 100), (710, 100), (497, 70), (497, 70), (355, 50), (455, 64), (0, 14),
    (0, 14), (3, 14), (0, 0), (20, 2),
]  # fmt: skip
"""El mercado de ``historia_larga`` al final de cada bloque: (deuda, participaciones)."""

DE_ANA = [
    (0, 0), (0, 1_000), (100, 1_000), (100, 1_000), (70, 1_000), (70, 900), (50, 600), (50, 600),
    (0, 600), (0, 0), (0, 0), (0, 0), (0, 0),
]  # fmt: skip
DE_LUIS = [*[(0, 0)] * 7, *[(14, 0)] * 4, (0, 0), (2, 0)]


def morpho(bloque: int, _contrato: str, datos: str) -> str:
    if datos.startswith(MP.MERCADO):
        de_prueba = datos.endswith(tm.MERCADO.hex())
        deuda = DEUDA[bloque] if de_prueba else (0, 0)
        return "0x" + "".join(map(palabra, (0, 0, *deuda, 0, 0)))
    de_quien = DE_ANA if datos.endswith(tm.ANA.hex()) else DE_LUIS
    return "0x" + "".join(map(palabra, (0, *de_quien[bloque])))


def conciliar_morpho(con: Conexion, d: Dia) -> list[Control]:
    llamar = nodo(morpho)
    return [calidad.deuda_morpho(con, llamar, d), calidad.posiciones_morpho(con, llamar, d)]


@pytest.mark.parametrize(
    ("antes", "ultimo"), [(0, 12), (0, 6), (6, 12), (7, 8), (8, 11), (10, 11), (11, 12)]
)
def test_morpho_cuadra(con: Conexion, antes: int, ultimo: int) -> None:
    """También cuando el redondeo deja el total en -1 y el contrato lo sube a 0 (bloques 8 y 11)."""
    tm.historia_larga(con)
    assert resumen(conciliar_morpho(con, tramo(antes, ultimo))) == [True, True]


@pytest.mark.parametrize("perdido", range(1, 13))
def test_morpho_nota_cada_evento_perdido(con: Conexion, perdido: int) -> None:
    tm.historia_larga(con)
    con.execute("DELETE FROM events_raw WHERE block = %s", (perdido,))
    controles = conciliar_morpho(con, tramo(0, 12))
    assert not all(resumen(controles))
    assert any("0x" + tm.MERCADO.hex() in f for c in controles for f in c.fallos)


def test_unos_intereses_perdidos_no_pasan_por_redondeo(con: Conexion) -> None:
    """El mercado se vacía después (bloque 8) y los totales cuadran: 0 con ellos o sin ellos."""
    tm.historia_larga(con)
    con.execute("DELETE FROM events_raw WHERE block = 3")
    deuda, _ = conciliar_morpho(con, tramo(0, 9))
    [fallo] = deuda.fallos
    assert "más de lo debido" in fallo


def test_morpho_nota_un_evento_repetido(con: Conexion) -> None:
    tm.historia_larga(con)
    con.execute(
        "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, topic1, topic2,"
        " topic3, data) SELECT block, ts, 1, tx_hash, address, topic0, topic1, topic2, topic3, data"
        " FROM events_raw WHERE block = 7"
    )
    assert resumen(conciliar_morpho(con, tramo(6, 7))) == [False, False]


def test_morpho_mira_los_mercados_sin_movimientos(con: Conexion) -> None:
    """Si se pierde todo lo de un mercado ese día, solo lo dice su total."""
    tm.insertar(con, "CreateMarket", 1, marketParams=bytes(5 * 32))
    deuda, posiciones = conciliar_morpho(con, tramo(1, 2))
    assert (deuda.revisados, len(deuda.fallos)) == (1, 1)
    assert (posiciones.revisados, posiciones.bien) == (0, False)


def test_limite_la_unica_garantia_del_dia_perdida_no_se_ve(con: Conexion) -> None:
    """El hueco que explica el módulo: el contrato no da el total de garantía de un mercado."""
    tm.historia_larga(con)
    con.execute("DELETE FROM events_raw WHERE block = 5")
    deuda, posiciones = conciliar_morpho(con, tramo(4, 5))
    assert (deuda.fallos, posiciones.fallos, posiciones.revisados) == ([], [], 0)


# ---------------------------------------------------------------------------------------- Aave V3

FINAL = 2_000_000
AAVE = {
    0: {},
    1: {ta.ANA: (1_000, 0)},
    2: {ta.ANA: (1_000, 300)},
    3: {ta.ANA: (1_000, 200)},
    4: {ta.ANA: (800, 200)},
    5: {ta.ANA: (690, 100), ta.TESORERIA: (10, 0)},
    1_576_805: {ta.ANA: (690, 100), ta.TESORERIA: (110, 0)},
    FINAL: {ta.ANA: (690, 0), ta.TESORERIA: (110, 0)},
}
"""Saldos escalados de ``historia`` al final de cada bloque: dirección → (depositado, debido)."""

INTERRUPTORES = {
    0: (False, 0), 1: (True, 0), 2: (True, 3), 3: (True, 3), 4: (True, 3), 5: (True, 3),
    1_576_805: (True, 3), FINAL: (False, 0),
}  # fmt: skip
"""De Ana, al final de cada bloque: si lo depositado es garantía y su e-Mode."""


def contratos_aave(bloque: int, contrato: str, datos: str) -> str:
    if contrato == aave.POOL.lower():
        funcion, usuario = datos[:10], bytes.fromhex(datos[-40:])
        garantia, emode = INTERRUPTORES[bloque] if usuario == ta.ANA else (False, 0)
        # Debe el activo (bit 0), que aquí no se mira, y es su garantía (bit 1)
        return "0x" + palabra({AP.CONFIGURACION: 1 + 2 * garantia, AP.EMODE: emode}[funcion])
    if bloque == 0:
        return "0x"  # los tokens del activo aún no se han creado
    lado = [ta.A_TOKEN, ta.DEUDA_TOKEN].index(bytes.fromhex(contrato[2:]))
    if datos == AP.TOTAL:
        return "0x" + palabra(sum(s[lado] for s in AAVE[bloque].values()))
    assert datos.startswith(calidad.SALDO)
    return "0x" + palabra(AAVE[bloque].get(bytes.fromhex(datos[-40:]), (0, 0))[lado])


@pytest.mark.parametrize(
    ("antes", "ultimo"), [(0, FINAL), (0, 1), (1, 4), (4, 5), (5, 1_576_805), (5, FINAL)]
)
def test_aave_cuadra(con: Conexion, antes: int, ultimo: int) -> None:
    ta.historia(con)
    assert resumen(calidad.aave(con, nodo(contratos_aave), tramo(antes, ultimo))) == [True] * 3


@pytest.mark.parametrize(
    ("evento", "cuadran_los_totales"),
    [
        ("Supply", False),
        ("Borrow", False),
        ("Repay", False),
        ("Withdraw", False),
        ("LiquidationCall", False),
        ("MintedToTreasury", False),
        ("DeficitCreated", False),
        # En el total no se nota (lo que uno pierde, otro gana), pero en las posiciones sí
        ("BalanceTransfer", True),
    ],
)
def test_aave_nota_cada_evento_perdido(
    con: Conexion, evento: str, cuadran_los_totales: bool
) -> None:
    ta.historia(con)
    tema = bytes.fromhex(aave.ABI[evento].topic0[2:])
    assert con.execute("DELETE FROM events_raw WHERE topic0 = %s", (tema,)).rowcount == 1
    controles = calidad.aave(con, nodo(contratos_aave), tramo(0, FINAL))
    assert resumen(controles) == [cuadran_los_totales, False, True]


@pytest.mark.parametrize(
    ("evento", "bloque", "antes"),
    [
        ("ReserveUsedAsCollateralEnabled", 1, 0),
        ("ReserveUsedAsCollateralDisabled", FINAL, 5),
        ("UserEModeSet", 2, 1),
        ("UserEModeSet", FINAL, 5),
    ],
)
def test_aave_nota_cada_interruptor_perdido(
    con: Conexion, evento: str, bloque: int, antes: int
) -> None:
    """No mueven ningún saldo: solo lo ve su propio control."""
    ta.historia(con)
    tema = bytes.fromhex(aave.ABI[evento].topic0[2:])
    borrados = con.execute(
        "DELETE FROM events_raw WHERE topic0 = %s AND block = %s", (tema, bloque)
    )
    assert borrados.rowcount == 1
    controles = calidad.aave(con, nodo(contratos_aave), tramo(antes, bloque))
    assert resumen(controles) == [True, True, False]


def test_aave_mira_los_activos_sin_movimientos(con: Conexion) -> None:
    ta.con_reserva(con)
    totales, posiciones, interruptores = calidad.aave(con, nodo(contratos_aave), tramo(1, 2))
    assert (totales.revisados, len(totales.fallos)) == (1, 1)
    assert (posiciones.revisados, posiciones.bien) == (0, False)
    assert not interruptores.bien


def test_aave_da_error_si_no_puede_mirar(con: Conexion) -> None:
    """Un token que falla, o un activo que no conocemos, no puede pasar por un 0."""
    ta.historia(con)
    with pytest.raises(RuntimeError, match="no respondió"):
        calidad.aave(con, nodo(lambda *_: None), tramo(0, 1))
    con.execute("DELETE FROM aave.reserves")
    with pytest.raises(ValueError, match=r"aave\.reserves"):
        calidad.aave(con, nodo(contratos_aave), tramo(0, 1))


# --------------------------------------------------------------------------- el HF de las fotos

FOTO = 500  # el bloque de la foto completa
A_LAS_00 = datetime(2026, 12, 24, 0, 3, tzinfo=UTC)
GARANTIA = 10**18
STRUCT = palabra(tf.USDC) * 4 + palabra(tf.LLTV)
SIN_GARANTIA_SUFICIENTE = "execution reverted: insufficient collateral"


def fotografiar_a(
    con: Conexion,
    protocolo: str,
    hf: float | None,
    quien: bytes = tm.ANA,
    deuda: float = 50.0,
    ts: datetime = A_LAS_00,
    bloque: int = FOTO,
) -> None:
    cifras = fotos.Cifras(None, None, 2 * deuda, deuda, hf)
    mercado = "0x" + tm.MERCADO.hex() if protocolo == "morpho" else aave.POOL
    foto = fotografiar.Foto(
        protocolo, mercado, "0x" + quien.hex(), bloque, int(ts.timestamp()), cifras
    )
    assert fotografiar.guardar(con, [foto]) == 1


def contratos_con(
    reales: Mapping[bytes, float], garantia: int = GARANTIA, error: str = SIN_GARANTIA_SUFICIENTE
) -> LlamarLote:
    """Aave y Morpho cuando el HF de cada dirección es el de ``reales``.

    Morpho, como el de verdad, no dice el HF: solo deja retirar garantía o falla con ``error``.
    """

    def leer(bloque: int, _contrato: str, datos: str) -> str:
        assert bloque == FOTO
        quien = bytes.fromhex(datos[-40:])
        if datos.startswith(AP.CUENTA):
            return "0x" + "".join(map(palabra, (0, 0, 0, 0, 0, int(reales[quien] * 10**18))))
        assert datos.startswith(MP.POSICION)
        return "0x" + "".join(map(palabra, (0, 1, garantia)))

    def retirar(params: Sequence[object]) -> Respuesta:
        llamada, bloque = params
        assert isinstance(llamada, dict)
        assert bloque == hex(FOTO)
        datos = llamada["data"].removeprefix(calidad.RETIRAR)
        quien = llamada["from"].removeprefix("0x")
        assert datos[:320] == STRUCT
        assert datos[384:] == palabra(quien) * 2  # solo de lo suyo, y para él
        queda = garantia - int(datos[320:384], 16)
        assert 0 <= queda < garantia  # retirar 0 también falla, pero por otro motivo
        sano = queda * reales[bytes.fromhex(quien)] >= garantia
        return {"result": "0x"} if sano else {"error": {"code": 3, "message": error}}

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        return [
            retirar(params)
            if params[0]["to"] == contrato_morpho.DIRECCION
            else nodo(leer)([(metodo, params)])[0]
            for metodo, params in llamadas
        ]

    return llamar


@pytest.fixture
def con_mercado(con: Conexion) -> Conexion:
    tf.mercado(con, tm.MERCADO, tf.USDC, tf.USDC, tf.USDC)
    return con


def salud_de(con: Conexion, llamar: LlamarLote, protocolo: str) -> Control:
    morpho_, aave_ = calidad.salud_fotos(con, llamar, tramo(0, 1_000))
    return morpho_ if protocolo == "morpho" else aave_


AMBOS = pytest.mark.parametrize("protocolo", ["morpho", "aave"])


@AMBOS
@pytest.mark.parametrize("real", [1.01, 1.5, 40.0])
@pytest.mark.parametrize(
    ("error", "bien"), [(0, True), (9e-4, True), (-9e-4, True), (1.1e-3, False), (-1.1e-3, False)]
)
def test_el_hf_se_aparta_menos_de_un_0_1_por_ciento(
    con_mercado: Conexion, protocolo: str, real: float, error: float, bien: bool
) -> None:
    fotografiar_a(con_mercado, protocolo, real * (1 + error))
    control = salud_de(con_mercado, contratos_con({tm.ANA: real}), protocolo)
    assert (control.revisados, control.bien) == (1, bien)
    assert all("0x" + tm.ANA.hex() in f for f in control.fallos)


@AMBOS
@pytest.mark.parametrize(
    ("guardado", "real", "bien"),
    [
        (0.9, 0.9, True),
        (0.9, 1.1, False),
        (1.1, 0.9, False),
        (0.9995, 1.0, True),
        # Pegadas a 1, sin margen para dejar un 0,1 % más de garantía
        (1.0005, 1.0004, True),
        (1.0005, 0.9, False),
        (1.0, 0.5, False),
        (0.0, 0.0, True),
    ],
)
def test_sana_o_liquidable(
    con_mercado: Conexion, protocolo: str, guardado: float, real: float, bien: bool
) -> None:
    fotografiar_a(con_mercado, protocolo, guardado)
    assert salud_de(con_mercado, contratos_con({tm.ANA: real}), protocolo).bien == bien


@AMBOS
@pytest.mark.parametrize("real", [0.5, 1.5])
def test_un_hf_vacio_es_un_fallo(con_mercado: Conexion, protocolo: str, real: float) -> None:
    fotografiar_a(con_mercado, protocolo, None)
    control = salud_de(con_mercado, contratos_con({tm.ANA: real}), protocolo)
    assert (control.revisados, len(control.fallos)) == (1, 1)


@pytest.mark.parametrize(("guardado", "bien"), [(0.0, True), (1.5, False)])
def test_morpho_sin_garantia_el_hf_es_0(con_mercado: Conexion, guardado: float, bien: bool) -> None:
    fotografiar_a(con_mercado, "morpho", guardado)
    control = salud_de(con_mercado, contratos_con({}, garantia=0), "morpho")
    assert (control.revisados, control.bien) == (1, bien)


def test_morpho_falla_por_otra_cosa(con_mercado: Conexion) -> None:
    """Otro error del contrato no dice que falte garantía; uno del nodo no dice nada."""
    fotografiar_a(con_mercado, "morpho", 1.5)
    otro = contratos_con({tm.ANA: 1.5}, error="execution reverted: transfer reverted")
    assert len(salud_de(con_mercado, otro, "morpho").fallos) == 1
    with pytest.raises(RuntimeError, match="no ha podido"):
        salud_de(con_mercado, contratos_con({tm.ANA: 1.5}, error="missing trie node"), "morpho")


@AMBOS
def test_solo_vale_la_foto_completa_del_dia(con_mercado: Conexion, protocolo: str) -> None:
    """Las de cada hora no traen deudas pequeñas, y las de otro día no cuentan."""
    llamar = contratos_con({tm.ANA: 1.5, tm.LUIS: 1.5})
    fotografiar_a(con_mercado, protocolo, 1.5, deuda=100.0, bloque=600)
    for ts in (datetime(2026, 12, 23, 23, 59, tzinfo=UTC), datetime(2026, 12, 25, tzinfo=UTC)):
        fotografiar_a(con_mercado, protocolo, 1.5, ts=ts, bloque=600)
    control = salud_de(con_mercado, llamar, protocolo)
    assert (control.revisados, control.bien) == (0, False)

    con_mercado.execute("DELETE FROM positions_snapshot")
    con_mercado.execute("DELETE FROM positions")
    a_la_1 = A_LAS_00.replace(hour=1)
    fotografiar_a(con_mercado, protocolo, 9.9, quien=tf.EVA, ts=a_la_1, bloque=600)
    fotografiar_a(con_mercado, protocolo, 1.5)
    fotografiar_a(con_mercado, protocolo, 1.5, quien=tm.LUIS, deuda=100.0)
    control = salud_de(con_mercado, llamar, protocolo)
    assert (control.revisados, control.bien) == (2, True)


@pytest.mark.parametrize("minuto", [2, 3])
def test_cada_protocolo_mira_lo_suyo(con_mercado: Conexion, minuto: int) -> None:
    """Las dos fotos pueden ser de la misma hora o no. Una deuda de céntimos solo cuenta en Aave."""
    de_aave = A_LAS_00.replace(minute=minuto)
    llamar = contratos_con({tm.ANA: 1.5, tm.LUIS: 3.0, tf.EVA: 2.0})
    fotografiar_a(con_mercado, "morpho", 1.5)
    fotografiar_a(con_mercado, "aave", 3.0, quien=tm.LUIS, ts=de_aave)
    fotografiar_a(con_mercado, "aave", 2.0, quien=tf.EVA, deuda=0.02, ts=de_aave)
    controles = calidad.salud_fotos(con_mercado, llamar, tramo(0, 1_000))
    assert [(c.revisados, c.bien) for c in controles] == [(1, True), (2, True)]


def test_morpho_no_mira_las_deudas_de_centimos(con_mercado: Conexion) -> None:
    fotografiar_a(con_mercado, "morpho", 1.5, deuda=calidad.DEUDA_MINIMA_MORPHO)
    fotografiar_a(con_mercado, "morpho", 9.9, quien=tm.LUIS, deuda=9.99)
    assert salud_de(con_mercado, contratos_con({tm.ANA: 1.5}), "morpho").revisados == 1


def muestra_de(con: Conexion) -> list[int]:
    _, muestra = calidad._muestra(con, tramo(0, 1_000), "aave", 0.0)
    assert len(muestra) == calidad.MUESTRA
    return [int.from_bytes(u, "big") for _, u, _ in muestra]


def test_la_muestra_es_al_azar_pero_se_repite(con: Conexion) -> None:
    for i in range(calidad.MUESTRA + 20):
        fotografiar_a(con, "aave", 1.5, quien=i.to_bytes(20, "big"))
    muestra = muestra_de(con)
    assert muestra_de(con) == muestra
    con.execute("UPDATE positions_snapshot SET block = block + 1")
    assert set(muestra_de(con)) != set(muestra)


@pytest.mark.parametrize(("al_borde", "elegidas"), [(10, 10), (70, 50), (150, 80)])
def test_media_muestra_para_las_que_estan_al_borde(
    con: Conexion, al_borde: int, elegidas: int
) -> None:
    """Las que hay si son pocas, 50 si son más, y más aún si faltan de las otras."""
    otras = 20 if al_borde == 150 else 100
    for i in range(al_borde + otras):
        hf, deuda = (1.05, 100.0) if i < al_borde else (1.05, 50.0) if i % 2 else (1.2, 100.0)
        fotografiar_a(con, "aave", hf, quien=i.to_bytes(20, "big"), deuda=deuda)
    assert sum(i < al_borde for i in muestra_de(con)) == elegidas


def test_hay_fotos_desde_la_primera(con: Conexion) -> None:
    """Un día anterior no tiene fotos, y es normal. Que falten después, no."""
    assert calidad.hay_fotos(con, tramo(0, 1))  # ninguna en toda la tabla: algo va mal
    fotografiar_a(con, "aave", 1.5)
    dias = [calidad.hay_fotos(con, Dia(date(2026, 12, d), 0, 1)) for d in (23, 24, 25)]
    assert dias == [False, True, True]


@pytest.mark.parametrize(("primera", "controles"), [(24, 7), (25, 5)])
def test_revisar_lo_mira_todo(
    con: Conexion, monkeypatch: pytest.MonkeyPatch, primera: int, controles: int
) -> None:
    """La conciliación, siempre; el HF, desde el día de la primera foto."""
    ta.historia(con)
    fotografiar_a(con, "aave", 1.5, ts=A_LAS_00.replace(day=primera))
    monkeypatch.setattr(calidad, "salud_fotos", lambda *_: [Control("HF", 1, [])] * 2)
    nombres = [c.nombre for c in calidad.revisar(con, nodo(contratos_aave), tramo(0, 1))]
    assert (len(nombres), nombres.count("HF")) == (controles, controles - 5)
