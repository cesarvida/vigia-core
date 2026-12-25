"""Tests de los eventos de un día contra otros nodos y de las horas, con una cadena inventada."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

import pytest
import test_calidad_hf as th
import test_directo as td
import test_fotografiar as tf
from ayudas import nodo_falso, palabra, un_dia

from vigia.bd import Conexion
from vigia.calidad import Control, Dia, eventos
from vigia.indexer import aave, abi, morpho
from vigia.indexer.getlogs import NodosDeEventos
from vigia.indexer.masiva import Filtro

FILTRO: Filtro = {("0x" + "bb" * 20, "0xbb"): ["0x" + "01" * 32]}
CADENA: td.Cadena = [[1], [2, 3], [], [4], [5, 6], [7], [8]]
"""El día va del bloque 1 al 5: el 0 es de la víspera y el 6, del día siguiente."""


def comparar(con: Conexion, *cadenas: td.Cadena | None) -> Control:
    """Nuestros eventos, los de ``CADENA``, contra un nodo por cadena. ``None``: no contesta."""
    td.empezar(con)
    td.actualizar(con, td.CadenaFalsa(CADENA), 6)
    nodos = {}
    for nombre, cadena in zip(("uno", "dos"), cadenas, strict=True):
        nodo = td.CadenaFalsa(cadena or [])
        nodos[nombre] = NodosDeEventos([nodo])
    return eventos.en_otros_nodos(con, FILTRO, nodos, un_dia(0, 5))


def con_cambio(bloque: int, numeros: list[int]) -> td.Cadena:
    return [numeros if b == bloque else suyos for b, suyos in enumerate(CADENA)]


def test_los_mismos_eventos(con: Conexion) -> None:
    control = comparar(con, CADENA, CADENA)
    assert (control.revisados, control.bien, list(control.avisos)) == (6, True, [])


@pytest.mark.parametrize("bloque", [0, 6])
def test_los_de_otros_dias_no_se_miran(con: Conexion, bloque: int) -> None:
    assert comparar(con, CADENA, con_cambio(bloque, [99, 98])).bien


@pytest.mark.parametrize(
    ("bloque", "numeros", "esperado"),
    [
        (1, [2, 3, 99], ["dos: faltan 1, el primero en el bloque 1"]),
        (5, [], ["dos: sobran 1, el primero en el bloque 5"]),
        (4, [99, 6], [f"dos: {que} 1, el primero en el bloque 4" for que in ("faltan", "sobran")]),
    ],
)
def test_un_evento_distinto_en_un_nodo(
    con: Conexion, bloque: int, numeros: list[int], esperado: Sequence[str]
) -> None:
    assert comparar(con, CADENA, con_cambio(bloque, numeros)).fallos == esperado
    al_reves = [texto.replace("dos", "uno") for texto in esperado]
    con.execute("TRUNCATE events_raw")
    assert comparar(con, con_cambio(bloque, numeros), CADENA).fallos == al_reves


def test_si_un_nodo_no_contesta(con: Conexion) -> None:
    """El primero solo guarda un mes: es un aviso. El segundo tiene que contestar."""
    control = comparar(con, None, CADENA)
    assert (control.revisados, control.bien, len(control.avisos)) == (6, True, 1)
    assert "uno no ha dado los eventos" in control.avisos[0]


def test_si_no_contesta_la_segunda_opinion(con: Conexion) -> None:
    control = comparar(con, CADENA, None)
    assert (control.revisados, control.bien, control.fallos, control.avisos) == (6, False, [], [])
    assert "dos no ha dado los eventos" in control.sin_mirar[0]


def test_se_siguen_los_dos_protocolos() -> None:
    """Morpho, el Pool de Aave y los aTokens de sus activos."""

    def pool(contrato: str, datos: str) -> str | None:
        if datos == abi.selector("getReservesList()"):
            return "0x" + palabra(32) + palabra(1) + palabra(tf.WETH)
        return tf.contratos()(contrato, datos)

    filtro = eventos.filtro_de_todos(nodo_falso(pool))
    contratos = {c.lower() for grupo in filtro for c in grupo}
    assert contratos == {morpho.DIRECCION.lower(), aave.POOL.lower(), tf.WETH[:-2] + "aa"}


# ------------------------------------------------------------------------------------- las horas

MEDIANOCHE = datetime(2026, 12, 24, tzinfo=UTC)
BUENAS = [(1, 0), (2, 2), (2, 2), (3, 2), (9, 86_399)]
"""(bloque, segundos desde medianoche). Dos bloques pueden caer en el mismo segundo."""


def horas(con: Conexion, eventos_: Sequence[tuple[int, int]], foto: int = 100) -> Control:
    """Un control con esos eventos, uno de cada día vecino y una foto en el bloque 2."""
    for i, (bloque, segundos) in enumerate([(0, -5), *eventos_, (10, 86_400)]):
        con.execute(
            "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, data)"
            " VALUES (%s, %s, %s, %s, %s, %s, '')",
            (bloque, MEDIANOCHE + timedelta(seconds=segundos), i, b"\x07" * 32, b"", b""),
        )
    th.fotografiar_a(con, "aave", 1.5, ts=MEDIANOCHE + timedelta(seconds=foto), bloque=2)
    en_la_cadena = int(MEDIANOCHE.timestamp()) + 100
    d = Dia(date(2026, 12, 24), 0, 9)
    return eventos.horas(con, lambda bloques: {b: en_la_cadena for b in bloques}, d)


def test_horas_posibles(con: Conexion) -> None:
    control = horas(con, BUENAS)
    assert (control.revisados, control.bien) == (5, True)


@pytest.mark.parametrize(
    ("malas", "primero"),
    [
        ([(1, 0), (2, 2), (2, 3)], 2),  # un bloque con dos horas
        ([(1, 5), (2, 4), (3, 6)], 2),  # anterior a la del bloque de antes
        ([(1, -1), (2, 4)], 1),  # de la víspera
        ([(1, 0), (9, 86_400)], 9),  # del día siguiente
    ],
)
def test_horas_imposibles(con: Conexion, malas: Sequence[tuple[int, int]], primero: int) -> None:
    [fallo] = horas(con, malas).fallos
    assert fallo.startswith("1 bloques") and f"el primero, el {primero} " in fallo


def test_la_foto_lleva_la_hora_de_su_bloque(con: Conexion) -> None:
    [fallo] = horas(con, BUENAS, foto=101).fallos
    assert "La foto del bloque 2" in fallo


@pytest.mark.parametrize("otra", [99, 101])
def test_una_foto_buena_no_tapa_otra_mala_del_mismo_bloque(con: Conexion, otra: int) -> None:
    ts = MEDIANOCHE + timedelta(seconds=otra)
    th.fotografiar_a(con, "aave", 1.5, quien=tf.EVA, ts=ts, bloque=2)
    control = horas(con, BUENAS)
    assert (control.revisados, len(control.fallos)) == (6, 1)
