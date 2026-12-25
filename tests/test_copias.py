"""La copia diaria de la base de datos (``db/copias/copiar.sh``), con órdenes de mentira.

El reloj lo pone cada test: cada ``sleep`` salta a la hora siguiente de una lista, y cuando no
quedan más, falla y con eso termina el bucle. Así pasan días en un momento.
"""

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

import pytest

GUION = Path(__file__).parents[1] / "db" / "copias" / "copiar.sh"

ORDENES = {
    "date": 'case "$1" in +%F) cut -c1-10 "$PRUEBA/ahora" ;; *) cat "$PRUEBA/ahora" ;; esac',
    "sleep": """echo "$1" >>"$PRUEBA/esperas"
[ -s "$PRUEBA/horas" ] || exit 1
head -n 1 "$PRUEBA/horas" >"$PRUEBA/ahora"
sed -i 1d "$PRUEBA/horas\"""",
    "pg_isready": "exit 0",
    "pg_dump": """echo "$*" >>"$PRUEBA/volcados"
[ ! -f "$PRUEBA/falla" ] || { rm "$PRUEBA/falla"; exit 1; }
[ ! -f "$PRUEBA/medianoche" ] || mv "$PRUEBA/medianoche" "$PRUEBA/ahora"
for a in "$@"; do case "$a" in --file=*) echo copia >"${a#--file=}" ;; esac; done""",
    "pg_restore": "exit 0",
}


def _sh() -> str | None:
    """En Windows, el ``sh`` es el de Git, que no suele estar en el PATH."""
    if os.name == "nt" and (git := shutil.which("git")):
        de_git = Path(git).parents[1] / "usr" / "bin" / "sh.exe"
        if de_git.is_file():
            return str(de_git)
    return shutil.which("sh")


SH = _sh()
pytestmark = pytest.mark.skipif(SH is None, reason="hace falta sh")


class Resultado(NamedTuple):
    copias: list[str]
    volcados: int
    hechas: list[str]  # a qué hora se apuntó cada «Copia hecha»
    errores: str
    esperas: list[str]


def ejecutar(
    carpeta: Path,
    ahora: str,
    despues: Sequence[str] = (),
    *,
    ya_hay: Sequence[str] = (),
    falla: bool = False,
    medianoche: str | None = None,
    otras_ordenes: Mapping[str, str] | None = None,
) -> Resultado:
    assert SH is not None
    ordenes, prueba, copias = (carpeta / n for n in ("ordenes", "prueba", "copias"))
    for d in (ordenes, prueba, copias):
        d.mkdir()
    for nombre, cuerpo in {**ORDENES, **(otras_ordenes or {})}.items():
        (ordenes / nombre).write_bytes(f"#!/bin/sh\n{cuerpo}\n".encode())
        (ordenes / nombre).chmod(0o755)
    (prueba / "ahora").write_bytes(f"{ahora}\n".encode())
    (prueba / "horas").write_bytes("".join(f"{h}\n" for h in despues).encode())
    for dia in ya_hay:
        (copias / f"vigia_{dia}.dump").write_bytes(b"anterior\n")
    if falla:
        (prueba / "falla").touch()
    if medianoche:
        (prueba / "medianoche").write_bytes(f"{medianoche}\n".encode())
    entorno = {
        **os.environ,
        "PATH": os.pathsep.join([str(ordenes), str(Path(SH).parent), os.environ["PATH"]]),
        "PRUEBA": prueba.as_posix(),
        "DIR_COPIAS": copias.as_posix(),
    }
    r = subprocess.run(
        [SH, GUION.as_posix(), "diaria"],
        env=entorno,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    def lineas(nombre: str) -> list[str]:
        f = prueba / nombre
        return f.read_text(encoding="utf-8").splitlines() if f.exists() else []

    return Resultado(
        sorted(p.name.removeprefix("vigia_").removesuffix(".dump") for p in copias.glob("*.dump")),
        len(lineas("volcados")),
        [x.split()[0] for x in r.stdout.splitlines() if x.endswith(" Copia hecha")],
        r.stderr,
        lineas("esperas"),
    )


def test_una_copia_al_dia_aunque_se_mire_cada_10_minutos(tmp_path: Path) -> None:
    horas = ["2026-12-25T11:00:00", "2026-12-25T23:00:00", "2026-12-26T00:00:00"]
    r = ejecutar(tmp_path, "2026-12-25T10:00:00", [*horas, "2026-12-26T01:00:00"])
    assert r.copias == ["2026-12-25", "2026-12-26"] and r.volcados == 2
    assert r.hechas == ["2026-12-25T10:00:00", "2026-12-26T00:00:00"]
    assert r.esperas == ["600"] * 5


def test_al_despertar_de_una_suspension_se_hace_la_del_dia(tmp_path: Path) -> None:
    r = ejecutar(tmp_path, "2026-12-25T10:00:00", ["2026-12-28T09:00:00"])
    assert r.copias == ["2026-12-25", "2026-12-28"]


def test_si_ya_esta_la_de_hoy_no_se_repite_al_reiniciar(tmp_path: Path) -> None:
    r = ejecutar(tmp_path, "2026-12-25T10:00:00", ya_hay=["2026-12-25"])
    assert r.volcados == 0 and r.hechas == []
    assert r.esperas == ["600"]  # ha mirado y se ha puesto a esperar


def test_una_copia_fallida_se_reintenta_a_la_hora(tmp_path: Path) -> None:
    horas = ["2026-12-25T10:50:00", "2026-12-25T11:00:00"]
    r = ejecutar(tmp_path, "2026-12-25T10:00:00", horas, falla=True)
    assert "LA COPIA HA FALLADO" in r.errores
    assert r.copias == ["2026-12-25"] and r.hechas == ["2026-12-25T11:00:00"]
    assert r.esperas == ["3000", "600", "600"]


def test_no_poder_borrar_una_antigua_no_estropea_la_de_hoy(tmp_path: Path) -> None:
    antiguas = [f"2026-12-{d:02d}" for d in range(1, 15)]
    rm = 'case "$*" in *vigia_*) exit 1 ;; esac\nexec /bin/rm "$@"'
    r = ejecutar(tmp_path, "2026-12-25T10:00:00", ya_hay=antiguas, otras_ordenes={"rm": rm})
    assert r.hechas == ["2026-12-25T10:00:00"] and r.esperas == ["600"]
    assert "No se han podido borrar" in r.errores and "HA FALLADO" not in r.errores
    assert r.copias == [*antiguas, "2026-12-25"]


def test_la_copia_lleva_el_dia_en_que_empieza(tmp_path: Path) -> None:
    r = ejecutar(tmp_path, "2026-12-25T23:59:59", medianoche="2026-12-26T00:00:05")
    assert r.copias == ["2026-12-25"]


def test_se_guardan_las_14_ultimas(tmp_path: Path) -> None:
    antiguas = [f"2026-12-{d:02d}" for d in range(1, 15)]
    r = ejecutar(tmp_path, "2026-12-25T10:00:00", ya_hay=antiguas)
    assert r.copias == [*antiguas[1:], "2026-12-25"]


def test_los_precios_no_van_en_la_copia_ni_sus_trozos(tmp_path: Path) -> None:
    """``--exclude-table-data`` a secas dejaría fuera la tabla, que está vacía, y no sus trozos."""
    ejecutar(tmp_path, "2026-12-25T10:00:00")
    pedido = (tmp_path / "prueba" / "volcados").read_text(encoding="utf-8").split()
    assert "--exclude-table-data-and-children=public.prices" in pedido
