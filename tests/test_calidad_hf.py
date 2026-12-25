"""Tests del factor de salud de las fotos contra los contratos, que son inventados."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

import pytest
import test_fotografiar as tf
import test_morpho_posiciones as tm
from ayudas import nodo_por_bloque, palabra, un_dia

from vigia.bd import Conexion
from vigia.calidad import Control
from vigia.calidad import hf as control_hf
from vigia.indexer import aave, fotografiar
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import morpho as contrato_morpho
from vigia.indexer import morpho_posiciones as MP
from vigia.risk import fotos
from vigia.rpc import Llamada, LlamarLote, Respuesta

FOTO = 500  # el bloque de la foto completa
A_LAS_00 = datetime(2026, 12, 24, 0, 3, tzinfo=UTC)
GARANTIA = 10**18
STRUCT = "".join(map(palabra, (tf.USDC, tf.WETH, tf.USDC, tf.USDC))) + palabra(tf.LLTV)
SIN_GARANTIA_SUFICIENTE = "execution reverted: insufficient collateral"


def fotografiar_a(
    con: Conexion,
    protocolo: str,
    hf: float | None,
    quien: bytes = tm.ANA,
    deuda: float = 50.0,
    ts: datetime = A_LAS_00,
    bloque: int = FOTO,
    garantia: int = GARANTIA,
) -> None:
    """``garantia``, en unidades mínimas del WETH, que es la de ``con_mercado``."""
    en_tokens = garantia / 10**18 if protocolo == "morpho" else None
    cifras = fotos.Cifras(en_tokens, None, 2 * deuda, deuda, hf)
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
        datos = llamada["data"].removeprefix(control_hf.RETIRAR)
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
            else nodo_por_bloque(leer)([(metodo, params)])[0]
            for metodo, params in llamadas
        ]

    return llamar


@pytest.fixture
def con_mercado(con: Conexion) -> Conexion:
    con.execute(
        "INSERT INTO tokens (address, decimals) VALUES (%s, 6), (%s, 18)", (tf.USDC, tf.WETH)
    )
    tf.mercado(con, tm.MERCADO, tf.WETH, tf.USDC, tf.USDC)
    return con


def salud_de(con: Conexion, llamar: LlamarLote, protocolo: str) -> Control:
    morpho_, aave_ = control_hf.contra_los_contratos(con, llamar, un_dia(0, 1_000))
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
    fotografiar_a(con_mercado, "morpho", guardado, garantia=0)
    control = salud_de(con_mercado, contratos_con({}, garantia=0), "morpho")
    assert (control.revisados, control.bien) == (1, bien)


@pytest.mark.parametrize("guardada", [0, GARANTIA // 1_000, GARANTIA - 10**10, GARANTIA * 1_000])
@pytest.mark.parametrize("hf", [0.9, 1.5])
def test_morpho_la_garantia_es_la_del_contrato(
    con_mercado: Conexion, guardada: int, hf: float
) -> None:
    """Aunque el HF esté bien: un error de decimales al guardarla no lo cambia."""
    fotografiar_a(con_mercado, "morpho", hf, garantia=guardada)
    [fallo] = salud_de(con_mercado, contratos_con({tm.ANA: hf}), "morpho").fallos
    assert "garantía" in fallo


def test_morpho_sin_la_garantia_guardada(con_mercado: Conexion) -> None:
    fotografiar_a(con_mercado, "morpho", 1.5)
    con_mercado.execute("UPDATE positions_snapshot SET collateral = NULL")
    assert not salud_de(con_mercado, contratos_con({tm.ANA: 1.5}), "morpho").bien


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
    controles = control_hf.contra_los_contratos(con_mercado, llamar, un_dia(0, 1_000))
    assert [(c.revisados, c.bien) for c in controles] == [(1, True), (2, True)]


def test_morpho_no_mira_las_deudas_de_centimos(con_mercado: Conexion) -> None:
    fotografiar_a(con_mercado, "morpho", 1.5, deuda=control_hf.DEUDA_MINIMA_MORPHO)
    fotografiar_a(con_mercado, "morpho", 9.9, quien=tm.LUIS, deuda=9.99)
    assert salud_de(con_mercado, contratos_con({tm.ANA: 1.5}), "morpho").revisados == 1


def muestra_de(con: Conexion) -> list[int]:
    _, muestra = control_hf._muestra(con, un_dia(0, 1_000), "aave", 0.0)
    assert len(muestra) == control_hf.MUESTRA
    return [int.from_bytes(u, "big") for _, u, _, _ in muestra]


def test_la_muestra_es_al_azar_pero_se_repite(con: Conexion) -> None:
    for i in range(control_hf.MUESTRA + 20):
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
