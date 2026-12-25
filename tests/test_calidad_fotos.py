"""Tests de los controles de las fotos: huecos, cifras imposibles y deuda sumada.

Parten de fotos de verdad, hechas con ``fotografiar.tomar`` sobre una historia inventada, y las
estropean de una en una.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
import test_calidad_hf as th
import test_fotografiar as tf
from ayudas import Contratos, palabra, un_dia

from vigia.bd import Conexion
from vigia.calidad import Dia, fotos
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import abi, fotografiar

DIA = Dia(date(2026, 9, 21), 0, 10_000)
"""El día de los bloques de ``test_fotografiar``."""

A_LA_HORA_DE_LA_FOTO = datetime.fromtimestamp(tf.HORAS[tf.BLOQUE_MORPHO], UTC)
DE_EVA = tf.MIAS // 200  # 5 dólares: solo salen en la foto completa
DEUDA_DE_EVA = 5 * 10**6
DEUDA_AAVE = 1_000 * 10**6 + DEUDA_DE_EVA
TOKEN_DEUDA = tf.USDC[:-2] + "dd"


def contratos(
    activos: int = tf.ACTIVOS, debido: int = DEUDA_AAVE, tasa: int = 0, sin_sumar: int = 0
) -> Contratos:
    """Los de ``test_fotografiar``, con la deuda total de Aave. Los intereses de Morpho llevan
    ``sin_sumar`` segundos sin apuntarse."""
    actualizado = tf.HORAS[tf.BLOQUE_MORPHO] - sin_sumar
    los_de_siempre = tf.contratos(activos, tasa, actualizado)

    def responder(contrato: str, datos: str) -> str | None:
        if datos.startswith(abi.selector("getReserveVariableDebtToken(address)")):
            return "0x" + palabra("0x" + datos[-40:-2] + "dd")
        if datos == AP.TOTAL:
            de_deuda = contrato.endswith("dd")
            depositado = 7 * 10**18
            return "0x" + palabra((debido * (contrato == TOKEN_DEUDA)) if de_deuda else depositado)
        return los_de_siempre(contrato, datos)

    return responder


def fotografiar_todo(con: Conexion, responder: Contratos | None = None) -> None:
    """Morpho: Ana, Luis y Eva deben entre los tres todo lo que se debe en el mercado.
    Aave: Luis y Eva."""
    tf.historia(con)
    con.execute(
        "UPDATE morpho.position_state SET borrow_shares = %s WHERE id = %s AND address = %s",
        (tf.PARTICIPACIONES - tf.MIAS - DE_EVA, tf.M_OK, tf.LUIS),
    )
    tf.posicion(con, tf.M_OK, tf.EVA, DE_EVA, 10**18)
    tf.saldo(con, tf.WETH, tf.EVA, 10**18, 0)
    tf.saldo(con, tf.USDC, tf.EVA, 0, DEUDA_DE_EVA)
    llamar = tf.nodo(responder or contratos())
    assert fotografiar.tomar(con, llamar, 0.0, cliente=tf.defillama()) == 5
    con.execute("UPDATE markets SET status_at = '2026-01-01Z'")
    con.execute(
        "UPDATE markets SET status = 'sin precio' WHERE market_id <> %s", ("0x" + tf.M_OK.hex(),)
    )


def deudas(con: Conexion, responder: Contratos | None = None) -> list[bool]:
    return [c.bien for c in fotos.deuda(con, tf.nodo(responder or contratos()), DIA)]


# ----------------------------------------------------------------------------------------- huecos


def test_hay_fotos_desde_la_primera(con: Conexion) -> None:
    """Un día anterior no tiene fotos, y es normal. Que falten después, no."""
    assert fotos.hay_fotos(con, un_dia(0, 1))  # ninguna en toda la tabla: algo va mal
    th.fotografiar_a(con, "aave", 1.5)
    dias = [fotos.hay_fotos(con, Dia(date(2026, 12, d), 0, 1)) for d in (23, 24, 25)]
    assert dias == [False, True, True]


def un_dia_de_fotos(con: Conexion) -> None:
    for protocolo in ("morpho", "aave"):
        for hora in range(24):
            ts = th.A_LAS_00 + timedelta(hours=hora)
            th.fotografiar_a(con, protocolo, 1.5, deuda=100.0, ts=ts, bloque=hora)
        th.fotografiar_a(con, protocolo, 1.5, quien=tf.EVA, bloque=0)


def test_un_dia_sin_huecos(con: Conexion) -> None:
    un_dia_de_fotos(con)
    control = fotos.huecos(con, un_dia(0, 1))
    assert (control.revisados, control.bien, list(control.avisos)) == (48, True, [])


@pytest.mark.parametrize("hora", [0, 13, 23])
def test_falta_una_hora(con: Conexion, hora: int) -> None:
    un_dia_de_fotos(con)
    cual = th.A_LAS_00 + timedelta(hours=hora)
    # La de la noche siguiente no la sustituye
    th.fotografiar_a(con, "aave", 1.5, ts=datetime(2026, 12, 25, 0, 3, tzinfo=UTC))
    con.execute(
        "DELETE FROM positions_snapshot AS s USING positions AS p"
        " WHERE p.id = s.position_id AND p.protocol = 'aave' AND s.ts = %s",
        (cual,),
    )
    fallos = fotos.huecos(con, un_dia(0, 1)).fallos
    assert f"{cual:%d-%m} {hora:02}:00 (aave)" in fallos[0]
    assert len(fallos) == 1


def test_falta_la_completa(con: Conexion) -> None:
    un_dia_de_fotos(con)
    con.execute("DELETE FROM positions_snapshot WHERE debt_usd < 100")
    [fallo] = fotos.huecos(con, un_dia(0, 1)).fallos
    assert "completa" in fallo


def test_una_foto_tardia_es_un_aviso(con: Conexion) -> None:
    un_dia_de_fotos(con)
    con.execute(
        "UPDATE positions_snapshot SET ts = ts + interval '20 minutes' WHERE ts = %s",
        (th.A_LAS_00.replace(hour=5),),
    )
    control = fotos.huecos(con, un_dia(0, 1))
    assert (control.bien, len(control.avisos)) == (True, 2)


# ------------------------------------------------------------------------------ cifras imposibles


def test_cifras_posibles(con: Conexion) -> None:
    """También sin dólares, si no hay precio, y con un HF de 0, si no queda garantía."""
    fotografiar_todo(con)
    con.execute("UPDATE positions_snapshot SET debt_usd = NULL, collateral_usd = NULL, hf = 0")
    control = fotos.imposibles(con, DIA)
    assert (control.revisados, control.bien) == (5, True)


@pytest.mark.parametrize(
    ("columna", "valores", "protocolo"),
    [
        ("hf", [None, "NaN", "Infinity", "-0.1"], "aave"),
        ("hf", [None, "NaN", "Infinity", "-0.1"], "morpho"),
        ("debt_usd", ["NaN", "Infinity", "-1"], "aave"),
        ("collateral_usd", ["NaN", "Infinity", "-1"], "morpho"),
        ("debt", [None, "NaN", "Infinity", "-1", "0"], "morpho"),
        ("collateral", [None, "NaN", "Infinity", "-1"], "morpho"),
    ],
)
def test_cifras_imposibles(
    con: Conexion, columna: str, valores: list[str | None], protocolo: str
) -> None:
    fotografiar_todo(con)
    for valor in valores:
        con.execute(
            f"UPDATE positions_snapshot AS s SET {columna} = %s FROM positions AS p"
            " WHERE p.id = s.position_id AND p.protocol = %s AND p.address = %s",
            (valor, protocolo, "0x" + tf.EVA.hex()),
        )
        [fallo] = fotos.imposibles(con, DIA).fallos
        assert "0x" + tf.EVA.hex() in fallo


@pytest.mark.parametrize("columna", ["debt_usd", "collateral_usd"])
def test_los_dolares_faltan_los_dos_o_ninguno(con: Conexion, columna: str) -> None:
    fotografiar_todo(con)
    con.execute(f"UPDATE positions_snapshot SET {columna} = NULL")
    assert len(fotos.imposibles(con, DIA).fallos) == 5


# ------------------------------------------------------------------ cifras que se contradicen


def test_cifras_que_no_se_contradicen(con: Conexion) -> None:
    """La de Eva no se mira: debe 5 $. A Luis le quedan 5 unidades mínimas de garantía."""
    fotografiar_todo(con)
    control = fotos.coherentes(con, DIA)
    assert (control.revisados, control.bien) == (2, True)


@pytest.mark.parametrize(
    ("cambio", "esperado"),
    [
        ("debt = debt * 1000", "lo prestado"),
        ("collateral = collateral * 1.001", "la garantía"),
        ("hf = hf * 1.01", "el HF"),
        ("collateral_usd = 0", "el HF"),
        # Todo en dólares, con otro precio: el HF no cambia, pero ya no es el de las demás
        ("debt_usd = debt_usd * 2, collateral_usd = collateral_usd * 2", "lo prestado"),
    ],
)
def test_cifras_que_se_contradicen(con: Conexion, cambio: str, esperado: str) -> None:
    """Las mismas posiciones una hora después, con una de ellas estropeada."""
    fotografiar_todo(con)
    con.execute(
        "INSERT INTO positions_snapshot (ts, position_id, block, collateral, debt, collateral_usd,"
        " debt_usd, hf) SELECT ts + interval '1 hour', position_id, block, collateral, debt,"
        " collateral_usd, debt_usd, hf FROM positions_snapshot"
    )
    assert fotos.coherentes(con, DIA).revisados == 4
    con.execute(
        f"UPDATE positions_snapshot AS s SET {cambio} FROM positions AS p"
        " WHERE p.id = s.position_id AND p.protocol = 'morpho' AND p.address = %s AND s.ts > %s",
        ("0x" + tf.ANA.hex(), A_LA_HORA_DE_LA_FOTO),
    )
    [fallo] = fotos.coherentes(con, DIA).fallos
    assert f"{(A_LA_HORA_DE_LA_FOTO + timedelta(hours=1)):%H:%M}" in fallo and esperado in fallo


# ------------------------------------------------------------------------------ la deuda, sumada


def test_la_deuda_suma_la_del_contrato(con: Conexion) -> None:
    fotografiar_todo(con)
    controles = fotos.deuda(con, tf.nodo(contratos()), DIA)
    assert [(c.revisados, c.bien, list(c.avisos)) for c in controles] == [
        (1, True, []),
        (2, True, []),
    ]


def test_solo_se_suma_la_foto_completa_de_cada_protocolo(con: Conexion) -> None:
    """Ni las de otras horas, ni la del otro protocolo, que puede ser del mismo segundo."""
    fotografiar_todo(con)
    otro = b"\xd4" * 20
    for protocolo, vecino in (("morpho", "aave"), ("aave", "morpho")):
        th.fotografiar_a(con, protocolo, 1.5, otro, 500.0, _hora_de(vecino), _bloque_de(vecino))
        una_hora_despues = _hora_de(protocolo) + timedelta(hours=1)
        th.fotografiar_a(con, protocolo, 1.5, otro, 500.0, una_hora_despues, 5_000)
    con.execute(
        "UPDATE positions SET market_id = %s WHERE protocol = 'morpho' AND address = %s",
        ("0x" + tf.M_OK.hex(), "0x" + otro.hex()),
    )
    con.execute("UPDATE positions_snapshot SET debt = 500 WHERE debt IS NULL")
    assert deudas(con) == [True, True]


def test_la_deuda_lleva_los_intereses_sin_apuntar(con: Conexion) -> None:
    """Con un 100 % anual y un día sin apuntarlos, el contrato aún no los suma en su total."""
    con_intereses = contratos(tasa=10**18 // (365 * 86_400), sin_sumar=86_400)
    fotografiar_todo(con, con_intereses)
    assert deudas(con, con_intereses) == [True, True]
    assert deudas(con) == [False, True]


@pytest.mark.parametrize("quien", [tf.LUIS, tf.EVA])
@pytest.mark.parametrize(
    ("protocolo", "bien"), [("morpho", [False, True]), ("aave", [True, False])]
)
@pytest.mark.parametrize("cambio", ["falta", "el doble"])
def test_una_posicion_mal(
    con: Conexion, quien: bytes, protocolo: str, bien: list[bool], cambio: str
) -> None:
    fotografiar_todo(con)
    if cambio == "falta" and quien == tf.EVA:
        # Sin ella, la foto ya no tendría ninguna deuda pequeña y no se vería que es la completa
        th.fotografiar_a(
            con, protocolo, 1.5, b"\xd4" * 20, 1e-6, _hora_de(protocolo), _bloque_de(protocolo)
        )
    cambiar = (
        "DELETE FROM positions_snapshot AS s USING positions AS p"
        if cambio == "falta"
        else "UPDATE positions_snapshot AS s SET debt = debt * 2, debt_usd = debt_usd * 2"
        " FROM positions AS p"
    )
    con.execute(
        cambiar + " WHERE p.id = s.position_id AND p.protocol = %s AND p.address = %s",
        (protocolo, "0x" + quien.hex()),
    )
    assert deudas(con) == bien


def _bloque_de(protocolo: str) -> int:
    return tf.BLOQUE_MORPHO if protocolo == "morpho" else tf.BLOQUE_AAVE


def _hora_de(protocolo: str) -> datetime:
    return datetime.fromtimestamp(tf.HORAS[_bloque_de(protocolo)], UTC)


@pytest.mark.parametrize(("de_mas", "bien"), [(900, True), (10_000, False)])
def test_el_redondeo_no_es_un_fallo(con: Conexion, de_mas: int, bien: bool) -> None:
    fotografiar_todo(con)
    assert deudas(con, contratos(activos=tf.ACTIVOS + de_mas)) == [bien, True]


@pytest.mark.parametrize(("de_mas", "bien"), [(900_000, True), (1_100_000, False)])
def test_en_aave_se_admite_un_dolar(con: Conexion, de_mas: int, bien: bool) -> None:
    fotografiar_todo(con)
    assert deudas(con, contratos(debido=DEUDA_AAVE + de_mas)) == [True, bien]


def test_sin_foto_completa_no_se_aprueba(con: Conexion) -> None:
    fotografiar_todo(con)
    con.execute("DELETE FROM positions_snapshot WHERE debt_usd < 100")
    controles = fotos.deuda(con, tf.nodo(contratos()), DIA)
    assert [(c.revisados, c.fallos) for c in controles] == [(0, ["No hay foto completa"])] * 2


@pytest.mark.parametrize(
    ("mercado", "minutos", "fallos", "avisos"),
    [
        (tf.M_RARO, 0, 1, 0),
        (tf.M_RARO, 1, 0, 1),  # cambió de estado después: no se sabe si tenía que salir
        (tf.M_NO_FIAR, 1, 0, 1),
        (tf.M_ROTO, 0, 0, 1),
        (tf.M_NO_FIAR, 0, 0, 0),
    ],
)
def test_un_mercado_que_no_sale(
    con: Conexion, mercado: bytes, minutos: int, fallos: int, avisos: int
) -> None:
    """Tiene deuda y era de fiar: falta en la foto. Con el oráculo roto, es normal."""
    fotografiar_todo(con)
    desde = A_LA_HORA_DE_LA_FOTO + timedelta(minutes=minutos)
    con.execute(
        "UPDATE markets SET status_at = %s, status = %s WHERE market_id = %s",
        (desde, "sin precio" if mercado == tf.M_NO_FIAR else "ok", "0x" + mercado.hex()),
    )
    control, _ = fotos.deuda(con, tf.nodo(contratos()), DIA)
    assert (len(control.fallos), len(control.avisos)) == (fallos, avisos)
    assert all("0x" + mercado.hex() in x for x in [*control.fallos, *control.avisos])


def test_el_polvo_no_cuenta(con: Conexion) -> None:
    """2.000 millones de unidades de un token de 18 decimales no son ni una mil millonésima."""
    fotografiar_todo(con)
    con.execute(
        "UPDATE markets SET status = 'ok', status_at = %s, loan_token = %s WHERE market_id = %s",
        (A_LA_HORA_DE_LA_FOTO, tf.WETH, "0x" + tf.M_RARO.hex()),
    )
    control, _ = fotos.deuda(con, tf.nodo(contratos()), DIA)
    assert (control.revisados, control.bien) == (2, True)
