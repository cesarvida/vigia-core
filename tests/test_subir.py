"""Las copias que salen del ordenador (``db/copias/subir.sh``), con un restic de mentira.

El almacén de mentira es una carpeta: existe cuando tiene dentro ``config``. Como en
``test_copias``, cada ``sleep`` salta al paso siguiente, y cuando no quedan más, falla y termina.
"""

import os
import subprocess
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import pytest
from test_copias import SH

GUION = Path(__file__).parents[1] / "db" / "copias" / "subir.sh"
pytestmark = pytest.mark.skipif(SH is None, reason="hace falta sh")

RESTIC = """echo "$*" >>"$PRUEBA/ordenes_restic"
if [ -f "$PRUEBA/falla" ] && [ "$(cut -d: -f1 "$PRUEBA/falla")" = "$1" ]; then
  exit "$(cut -d: -f2 "$PRUEBA/falla")"
fi
case "$1" in
  cat)
    [ ! -f "$PRUEBA/bloqueado" ] || case "$*" in *--no-lock*) ;; *) exit 11 ;; esac
    [ -f "$PRUEBA/config" ] || exit 10
    ;;
  init) echo creado >"$PRUEBA/config" ;;
  unlock)
    rm -f "$PRUEBA/bloqueado"
    [ ! -f "$PRUEBA/mismo_numero" ] || kill -HUP "$PPID"
    ;;
  *) [ ! -f "$PRUEBA/bloqueado" ] || exit 11 ;;
esac"""
# En cada espera aparece una copia nueva, si queda alguna en la lista, y se arregla lo que fallaba
SLEEP = """echo "$1" >>"$PRUEBA/esperas"
rm -f "$PRUEBA/falla"
[ -s "$PRUEBA/copias_nuevas" ] || exit 1
echo copia >"$DIR_COPIAS/$(head -n 1 "$PRUEBA/copias_nuevas")"
sed -i 1d "$PRUEBA/copias_nuevas\""""


class Nube:
    """Un ordenador con copias hechas y un almacén vacío."""

    def __init__(self, carpeta: Path) -> None:
        self.ordenes, self.prueba, self.copias, self.estado = (
            carpeta / n for n in ("ordenes", "prueba", "copias", "estado")
        )
        for d in (self.ordenes, self.prueba, self.copias, self.estado):
            d.mkdir()
        for nombre, cuerpo in {"restic": RESTIC, "sleep": SLEEP}.items():
            (self.ordenes / nombre).write_bytes(f"#!/bin/sh\n{cuerpo}\n".encode())
            (self.ordenes / nombre).chmod(0o755)
        self.variables = {"RESTIC_REPOSITORY": "/almacen", "RESTIC_PASSWORD": "secreta"}

    def hay_copias(self, *dias: str) -> None:
        for dia in dias:
            copia = self.copias / f"vigia_{dia}.dump"
            copia.write_bytes(b"copia\n")
            hora = datetime.fromisoformat(f"{dia}T08:56:09+00:00").timestamp()
            os.utime(copia, (hora, hora))

    def falla(self, orden: str, codigo: int = 1) -> None:
        (self.prueba / "falla").write_bytes(f"{orden}:{codigo}\n".encode())

    def subir(self, *opciones: str, nuevas: Sequence[str] = ()) -> subprocess.CompletedProcess[str]:
        assert SH is not None
        lista = "".join(f"vigia_{d}.dump\n" for d in nuevas)
        (self.prueba / "copias_nuevas").write_bytes(lista.encode())
        (self.prueba / "ordenes_restic").unlink(missing_ok=True)
        ajenas = ("RESTIC_", "AWS_", "B2_")  # las del .env de quien ejecuta los tests
        limpio = {k: v for k, v in os.environ.items() if not k.startswith(ajenas)}
        ruta = [str(self.ordenes), str(Path(SH).parent), os.environ["PATH"]]
        return subprocess.run(
            [SH, GUION.as_posix(), *opciones],
            env={
                **limpio,
                "PATH": os.pathsep.join(ruta),
                "PRUEBA": self.prueba.as_posix(),
                "DIR_COPIAS": self.copias.as_posix(),
                "DIR_ESTADO": self.estado.as_posix(),
                "TZ": "UTC",
                **self.variables,
            },
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

    def hecho(self) -> list[str]:
        """Las órdenes que ha recibido restic, por su nombre."""
        f = self.prueba / "ordenes_restic"
        lineas = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
        return [linea.split()[0] for linea in lineas]

    def orden(self, nombre: str) -> str:
        texto = (self.prueba / "ordenes_restic").read_text(encoding="utf-8")
        [linea] = [x for x in texto.splitlines() if x.startswith(nombre)]
        return linea

    def subida(self) -> str:
        f = self.estado / "subida"
        return f.read_text(encoding="utf-8").strip() if f.exists() else ""


@pytest.fixture
def nube(tmp_path: Path) -> Nube:
    return Nube(tmp_path)


def test_sube_la_ultima_copia_y_crea_el_almacen_la_primera_vez(nube: Nube) -> None:
    nube.hay_copias("2026-12-27", "2026-12-28")
    (nube.copias / "antes_migraciones_2026-12-29.dump").touch()  # no es de las diarias
    r = nube.subir()
    assert r.returncode == 0, r.stderr
    assert nube.hecho() == ["cat", "init", "unlock", "backup", "check", "forget"]
    backup = nube.orden("backup")
    assert backup.endswith("/vigia_2026-12-28.dump")
    assert "--time 2026-12-28 08:56:09" in backup  # la hora de la copia, no la de la subida
    assert nube.subida() == "vigia_2026-12-28.dump"
    assert nube.subir().returncode == 0
    assert "init" not in nube.hecho()


def test_las_antiguas_se_borran_sin_agruparlas_por_nombre(nube: Nube) -> None:
    """Cada día el archivo se llama distinto: agrupadas por ruta, no se borraría ninguna."""
    nube.hay_copias("2026-12-28")
    nube.subir()
    for orden in ("backup", "forget"):
        assert "--host vigia --group-by host " in nube.orden(orden)
    assert "--keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune" in nube.orden("forget")


def test_cada_copia_se_sube_una_sola_vez(nube: Nube) -> None:
    nube.hay_copias("2026-12-27")
    r = nube.subir("diaria", nuevas=["2026-12-27", "2026-12-28", "2026-12-28"])
    assert nube.hecho().count("backup") == 2
    assert [x.split()[-1] for x in r.stdout.splitlines()] == [
        "vigia_2026-12-27.dump",
        "vigia_2026-12-28.dump",
    ]
    esperas = (nube.prueba / "esperas").read_text(encoding="utf-8").split()
    assert esperas == ["600"] * 4


@pytest.mark.parametrize("orden", ["cat", "init", "unlock", "backup", "check", "forget"])
def test_si_algo_falla_no_se_da_por_subida_y_se_repite(nube: Nube, orden: str) -> None:
    nube.hay_copias("2026-12-28")
    nube.falla(orden)
    assert nube.subir().returncode != 0
    assert nube.hecho()[-1] == orden and nube.subida() == ""
    nube.falla(orden)
    r = nube.subir("diaria", nuevas=["2026-12-28"])
    assert "vigia_2026-12-28.dump NO SE HA SUBIDO" in r.stderr
    assert nube.subida() == "vigia_2026-12-28.dump"


def test_una_contrasena_mala_no_crea_otro_almacen(nube: Nube) -> None:
    nube.hay_copias("2026-12-28")
    nube.falla("cat", 12)
    assert nube.subir().returncode == 12
    assert nube.hecho() == ["cat"]


def test_si_el_almacen_desaparece_no_se_crea_otro_vacio(nube: Nube) -> None:
    nube.hay_copias("2026-12-28")
    nube.subir()
    (nube.prueba / "config").unlink()
    r = nube.subir()
    assert r.returncode == 1 and "El almacén ya no está" in r.stderr
    assert nube.hecho() == ["cat"]


def test_un_corte_al_comprobar_o_al_borrar_no_para_las_copias_para_siempre(nube: Nube) -> None:
    """Esos dos pasos dejan un bloqueo con el que falla hasta leer la configuración."""
    nube.hay_copias("2026-12-28")
    nube.subir()
    (nube.prueba / "bloqueado").touch()
    assert nube.subir().returncode == 0


@pytest.mark.parametrize("direccion", ["s3.region.backblazeb2.com/copias", "copias", "local:x"])
def test_una_direccion_que_no_sale_del_ordenador_no_vale(nube: Nube, direccion: str) -> None:
    nube.hay_copias("2026-12-28")
    nube.variables["RESTIC_REPOSITORY"] = direccion
    r = nube.subir()
    assert r.returncode == 1 and "RESTIC_REPOSITORY" in r.stderr
    assert nube.hecho() == [] and nube.subida() == ""


def test_un_bloqueo_antiguo_con_nuestro_numero_de_proceso_no_nos_mata(nube: Nube) -> None:
    """restic manda SIGHUP al proceso que tenga el número del que dejó el bloqueo."""
    nube.hay_copias("2026-12-28")
    (nube.prueba / "mismo_numero").touch()
    assert nube.subir().returncode == 0
    assert nube.subida() == "vigia_2026-12-28.dump"


def test_sin_copias_no_se_toca_el_almacen(nube: Nube) -> None:
    assert nube.subir().returncode == 1
    nube.subir("diaria")
    assert nube.hecho() == []


@pytest.mark.parametrize("falta", ["RESTIC_REPOSITORY", "RESTIC_PASSWORD", "B2_KEY_ID"])
def test_dice_que_variable_falta(nube: Nube, falta: str) -> None:
    nube.hay_copias("2026-12-28")
    nube.variables["RESTIC_REPOSITORY"] = "s3:https://almacen.ejemplo/copias"
    if falta in nube.variables:
        nube.variables[falta] = ""  # así llega de Docker lo que no está en .env
    r = nube.subir()
    assert r.returncode != 0 and falta in r.stderr
    assert "secreta" not in r.stderr and nube.hecho() == []
