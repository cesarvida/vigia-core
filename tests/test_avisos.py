"""Tests del programa de los avisos: cómo se prepara, qué manda y que nada lo para. Sin red."""

import sys
from datetime import datetime
from functools import partial
from pathlib import Path

import psycopg
import pytest
from ayudas import guion

from vigia import bd, config
from vigia.alerts import telegram
from vigia.alerts.telegram import NoEntregado
from vigia.vigilante import LIMITES, Lectura, Vigilante, leer


class Fin(Exception):
    """Corta el programa, que no termina nunca."""


class TelegramFalso:
    """Ocupa el sitio de la clase ``Telegram``: al crear un bot, se da él mismo."""

    def __init__(self) -> None:
        self.chats: dict[str, str] = {}
        self.enviados: list[str] = []
        self.falla = False

    def __call__(self, clave: str, chat: str = "") -> "TelegramFalso":
        assert clave == "valor de TELEGRAM_BOT_TOKEN"
        assert chat in ("", "valor de TELEGRAM_CHAT_ID")
        return self

    def conversaciones(self) -> dict[str, str]:
        return self.chats

    def contesta(self) -> bool:
        return not self.falla

    def enviar(self, texto: str) -> None:
        if self.falla:
            raise NoEntregado("Telegram respondió 401: Unauthorized")
        self.enviados.append(texto)


@pytest.fixture
def falso(monkeypatch: pytest.MonkeyPatch) -> TelegramFalso:
    bot = TelegramFalso()
    monkeypatch.setattr(telegram, "Telegram", bot)
    monkeypatch.setattr(config, "iniciar_log", lambda: None)
    monkeypatch.setattr(config, "variable", lambda nombre: f"valor de {nombre}")
    return bot


def ejecutar(monkeypatch: pytest.MonkeyPatch, *opciones: str) -> None:
    monkeypatch.setattr(sys, "argv", ["avisos.py", *opciones])
    guion("avisos").main()


def test_dice_quien_ha_escrito_al_bot(
    monkeypatch: pytest.MonkeyPatch,
    falso: TelegramFalso,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="Nadie ha escrito"):
        ejecutar(monkeypatch, "--chats")
    falso.chats = {"42": "Ada"}
    ejecutar(monkeypatch, "--chats")
    assert capsys.readouterr().out == "TELEGRAM_CHAT_ID=42  # Ada\n"


def test_mensaje_de_prueba(monkeypatch: pytest.MonkeyPatch, falso: TelegramFalso) -> None:
    ejecutar(monkeypatch, "--probar")
    assert len(falso.enviados) == 1
    falso.falla = True
    with pytest.raises(SystemExit, match="401"):
        ejecutar(monkeypatch, "--probar")


@pytest.mark.parametrize("fallo", [psycopg.OperationalError("caída"), ValueError("inesperado")])
def test_ningun_fallo_lo_para(
    monkeypatch: pytest.MonkeyPatch, falso: TelegramFalso, tmp_path: Path, fallo: Exception
) -> None:
    """Pero con uno inesperado no toca la memoria: así Docker ve que algo va mal."""
    avisos = guion("avisos")
    vueltas = 0
    memoria = tmp_path / "memoria.json"

    def conectar(_: str) -> None:
        raise fallo

    def esperar(segundos: float) -> None:
        nonlocal vueltas
        assert segundos == 60
        vueltas += 1
        if vueltas == 3:
            raise Fin

    monkeypatch.setattr(bd, "conectar", conectar)
    monkeypatch.setattr(avisos.time, "sleep", esperar)
    monkeypatch.setattr(sys, "argv", ["avisos.py", "--memoria", str(memoria)])
    with pytest.raises(Fin):
        avisos.main()
    assert memoria.exists() == isinstance(fallo, psycopg.Error)


def test_manda_el_resumen_leyendo_la_base_de_datos_sin_poder_escribir(
    monkeypatch: pytest.MonkeyPatch, falso: TelegramFalso, tmp_path: Path, url_bd: str
) -> None:
    avisos = guion("avisos")
    (tmp_path / "vigia_2026-12-25.dump").touch()
    subida = tmp_path / "subida"
    subida.write_text("vigia_2026-12-24.dump\n", encoding="utf-8")
    reloj = 0.0
    opciones: set[str] = set()

    def esperar(segundos: float) -> None:
        nonlocal reloj
        reloj += segundos
        if reloj > LIMITES["ingesta"]:
            raise Fin

    def mirar(
        con: bd.Conexion, copias: Path, ahora: datetime, desde: datetime, subida: Path
    ) -> Lectura:
        for nombre in ("transaction_read_only", "statement_timeout"):
            fila = con.execute("SELECT current_setting(%s)", (nombre,)).fetchone()
            assert fila
            opciones.add(fila[0])
        return leer(con, copias, ahora, desde, subida)

    variables = {"DATABASE_URL": url_bd}
    monkeypatch.setattr(config, "variable", lambda n: variables.get(n, f"valor de {n}"))
    monkeypatch.setattr(avisos, "leer", mirar)
    con_reloj = partial(Vigilante, reloj=lambda: reloj, pared=lambda: 1_798_351_200 + reloj)
    monkeypatch.setattr(avisos, "Vigilante", con_reloj)
    monkeypatch.setattr(avisos.time, "sleep", esperar)
    memoria = str(tmp_path / "memoria.json")
    argumentos = ["avisos.py", "--resumen", "0", "--copias", str(tmp_path), "--memoria", memoria]
    monkeypatch.setattr(sys, "argv", [*argumentos, "--subida", str(subida)])
    with pytest.raises(Fin):
        avisos.main()
    assert opciones == {"on", "20s"}
    # La base de datos está vacía: primero avisa de que la ingesta está parada
    assert len(falso.enviados) == 2
    assert falso.enviados[0].startswith("🔴 La ingesta no trae bloques nuevos")
    assert "Última copia: 2026-12-25" in falso.enviados[-1]
    assert "Última copia fuera del ordenador: 2026-12-24" in falso.enviados[-1]
