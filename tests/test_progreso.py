"""Tests del progreso de cada proceso."""

from datetime import timedelta

from vigia import progreso
from vigia.bd import Conexion


def test_cuanto_puede_llevar_parado_cada_proceso(con: Conexion) -> None:
    hace = {
        "estado.morpho": timedelta(minutes=29),
        "eventos.morpho": timedelta(minutes=31),
        progreso.REGLAS: timedelta(hours=5),
        progreso.REVISION: timedelta(hours=49),
        progreso.FOTOS: timedelta(minutes=121),
    }
    for proceso, retraso in hace.items():
        progreso.anotar(con, proceso, 7)
        con.execute(
            "UPDATE progress SET updated_at = now() - %s::interval WHERE process = %s",
            (retraso, proceso),
        )
    estados = progreso.estados(con)
    assert [(e.proceso, e.bloque, e.retraso) for e in estados] == [
        (p, 7, hace[p]) for p in sorted(hace)
    ]
    parados = {"eventos.morpho", progreso.FOTOS, progreso.REVISION}
    assert {e.proceso for e in estados if e.parado} == parados
    assert {e.proceso for e in progreso.parados(estados, recuperando=False)} == parados
    # Recuperando fotos, los mercados no se revisan a propósito
    sin_revision = parados - {progreso.REVISION}
    assert {e.proceso for e in progreso.parados(estados, recuperando=True)} == sin_revision


def test_anotar_pone_el_retraso_a_cero(con: Conexion) -> None:
    progreso.anotar(con, "eventos.morpho", 7)
    con.execute("UPDATE progress SET updated_at = now() - interval '1 day'")
    progreso.anotar(con, "eventos.morpho", 8)
    assert progreso.estados(con) == [progreso.Estado("eventos.morpho", 8, timedelta(0))]


def test_las_fotos_no_dan_la_ingesta_por_parada_antes_de_dos_horas(con: Conexion) -> None:
    progreso.anotar(con, progreso.FOTOS, 7)
    con.execute("UPDATE progress SET updated_at = now() - interval '119 minutes'")
    assert [e.parado for e in progreso.estados(con)] == [False]
