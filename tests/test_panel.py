"""El panel de Grafana: sus consultas dicen la verdad, también sin datos, y no pueden escribir."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from vigia.bd import Conexion

RUTA = Path(__file__).parents[1] / "grafana" / "paneles" / "salud.json"
PANELES = {p["title"]: p for p in json.loads(RUTA.read_text(encoding="utf-8"))["panels"]}


def filas(con: Conexion, panel: str) -> list[tuple[Any, ...]]:
    """Lo que devuelve la consulta de un panel, con el tramo de tiempo que pondría Grafana."""
    [destino] = PANELES[panel]["targets"]
    sql = destino["rawSql"].replace("$__timeFilter(ts)", "ts > now() - interval '7 days'")
    return con.execute(sql).fetchall()


@pytest.fixture
def con_lectura(con: Conexion) -> Conexion:
    """Sin datos y con los permisos del usuario del panel."""
    con.execute("SET LOCAL ROLE vigia_lectura")
    return con


def informe(con: Conexion, hace: int, resultado: str, fallos: str = "{}", sin: str = "{}") -> str:
    """Guarda el informe de hace esos días, con un control, y devuelve la fecha."""
    dia = datetime.now(UTC).date() - timedelta(days=hace)
    con.execute(
        "INSERT INTO quality_reports (day, result, tried_at) VALUES (%s, %s, now())",
        (dia, resultado),
    )
    con.execute(
        "INSERT INTO quality_checks (day, position, name, checked, failures, warnings, unchecked)"
        " VALUES (%s, 1, 'Fotos', 24, %s, '{}', %s)",
        (dia, fallos, sin),
    )
    return f"{dia:%d-%m-%Y}"


@pytest.fixture
def con_datos(con: Conexion) -> Conexion:
    """De cada cosa, lo último y algo que no hay que confundir con ello."""
    con.execute("INSERT INTO progress (process, block) VALUES ('fotos.hf', 7), ('eventos.aave', 9)")
    con.execute(
        "INSERT INTO events_raw (block, ts, log_index, tx_hash, address, topic0, finalized) VALUES"
        " (6, now() - interval '9 minutes', 0, '', '', '', false),"
        " (7, now() - interval '1 minute', 1, '', '', '', false),"
        " (8, now(), 2, '', '', '', true)"  # los definitivos no dicen si la ingesta va al día
    )
    # Dos fotos en la misma hora, de una y de dos posiciones, y otra dos horas antes
    con.execute(
        "WITH p AS (INSERT INTO positions (protocol, market_id, address)"
        " VALUES ('aave', '', 'a'), ('aave', '', 'b') RETURNING id, address)"
        " INSERT INTO positions_snapshot (ts, position_id, block)"
        " SELECT date_trunc('hour', now()) - hace, id, 7 FROM p CROSS JOIN"
        " (VALUES (interval '3 hours', 'b'), (interval '2 hours 50 minutes', 'a'),"
        " (interval '5 hours', 'a')) f (hace, hasta) WHERE address <= hasta"
    )
    con.execute(
        "INSERT INTO quality_reports (day, result, tried_at)"
        " VALUES ('2026-12-25', 'failed', now()), ('2026-12-24', 'ok', now())"
    )
    con.execute(
        "INSERT INTO quality_checks (day, position, name, checked, failures, warnings, unchecked)"
        " VALUES ('2026-12-25', 1, 'Horas', 24, '{}', '{un aviso}', '{}'),"
        " ('2026-12-25', 2, 'Fotos', 24, '{falta una}', '{}', '{}'),"
        " ('2026-12-25', 3, 'Eventos', 0, '{}', '{}', '{}'),"
        " ('2026-12-25', 4, 'HF', 24, '{}', '{}', '{un nodo}'),"
        " ('2026-12-24', 1, 'Horas', 24, '{}', '{}', '{}')"
    )
    con.execute("SET LOCAL ROLE vigia_lectura")
    return con


def test_las_cifras_de_arriba(con_datos: Conexion) -> None:
    assert filas(con_datos, "Último evento, hace") == [(60,)]
    [(foto,)] = filas(con_datos, "Última foto del HF, hace")
    assert 170 * 60 <= foto < 230 * 60
    assert filas(con_datos, "Fotos por recuperar") == [(2,)]  # la de la hora en curso aún no toca
    [(ocupa,)] = filas(con_datos, "Base de datos")
    assert ocupa > 0


@pytest.mark.parametrize(
    "panel",
    [
        "Último evento, hace",
        "Última foto del HF, hace",
        "Fotos por recuperar",
        "Último informe de calidad",
    ],
)
def test_sin_datos_ninguna_cifra_sale_en_verde(con_lectura: Conexion, panel: str) -> None:
    """Grafana pinta el vacío del primer color, el verde, si no se le dice otra cosa."""
    assert filas(con_lectura, panel) == [(None,)]
    avisos = PANELES[panel]["fieldConfig"]["defaults"]["mappings"]
    [vacio] = [m["options"] for m in avisos if m["type"] == "special"]
    assert vacio["match"] == "null+nan"
    assert vacio["result"]["color"] in ("yellow", "red")


def test_una_barra_por_hora_aunque_haya_dos_fotos(con_datos: Conexion) -> None:
    barras = filas(con_datos, "Posiciones en cada foto")
    assert [n for _, n in barras] == [1, 2]
    assert (barras[1][0] - barras[0][0]).total_seconds() == 2 * 3600


def test_los_procesos(con_datos: Conexion) -> None:
    procesos = filas(con_datos, "Por dónde va cada proceso")
    assert procesos == [("eventos.aave", 9, 0), ("fotos.hf", 7, 0)]


def test_solo_pasa_el_control_que_lo_ha_mirado_todo(con_datos: Conexion) -> None:
    assert filas(con_datos, "Los últimos 30 informes de calidad") == [
        ("25-12-2026", "failed", "1 de 4", "Fotos; Eventos; HF"),
        ("24-12-2026", "ok", "1 de 1", None),
    ]


@pytest.mark.parametrize(
    ("hace", "resultado", "fallos", "sin", "dice"),
    [
        (1, "ok", "{}", "{}", "ok"),
        (2, "ok", "{}", "{}", "ok"),  # el de ayer aún puede estar por hacer
        (3, "ok", "{}", "{}", "old"),
        (1, "incomplete", "{}", "{un nodo}", "incomplete"),
        (1, "incomplete", "{falta una}", "{un nodo}", "failed"),  # como en los avisos
        (3, "failed", "{falta una}", "{}", "failed"),
    ],
)
def test_el_ultimo_informe(
    con: Conexion, hace: int, resultado: str, fallos: str, sin: str, dice: str
) -> None:
    dia = informe(con, hace, resultado, fallos, sin)
    assert filas(con, "Último informe de calidad") == [(dice,)]
    [fila] = filas(con, "Los últimos 30 informes de calidad")
    assert fila[:2] == (dia, "failed" if fallos != "{}" else resultado)


@pytest.mark.parametrize(("minutos", "dice"), [(5, None), (60, 3600)])
def test_bajando_lo_que_falta_solo_se_da_por_bueno_si_avanza(
    con: Conexion, minutos: int, dice: int | None
) -> None:
    con.execute(
        "INSERT INTO progress (process, block, updated_at)"
        " VALUES ('eventos.aave', 7, now() - %s), ('fotos.hf', 7, now())",
        (timedelta(minutes=minutos),),
    )
    assert filas(con, "Último evento, hace") == [(dice,)]
