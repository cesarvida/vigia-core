"""Tests de los mensajes de Telegram, sin red."""

import json
import traceback
from collections.abc import Callable

import httpx
import pytest

from vigia.alerts.telegram import LARGO_MAXIMO, NoEntregado, Telegram

CLAVE = "123:SECRETO"


def bot(responder: Callable[[httpx.Request], httpx.Response]) -> Telegram:
    return Telegram(CLAVE, "42", transport=httpx.MockTransport(responder))


def test_envia_el_texto_a_su_conversacion() -> None:
    peticiones: list[httpx.Request] = []

    def responder(peticion: httpx.Request) -> httpx.Response:
        peticiones.append(peticion)
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot(responder).enviar("¡Hola! 🟢")
    [p] = peticiones
    assert (p.method, str(p.url)) == ("POST", f"https://api.telegram.org/bot{CLAVE}/sendMessage")
    assert json.loads(p.content) == {"chat_id": "42", "text": "¡Hola! 🟢"}


def test_un_mensaje_larguisimo_se_corta() -> None:
    def responder(peticion: httpx.Request) -> httpx.Response:
        assert len(json.loads(peticion.content)["text"]) == LARGO_MAXIMO
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot(responder).enviar("a" * 10_000)


def sin_red(peticion: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"no se llega a {peticion.url}")


def se_corta(_: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("a mitad de la respuesta")


@pytest.mark.parametrize(
    ("responder", "motivo"),
    [
        (sin_red, "ConnectError"),
        (se_corta, "ReadTimeout"),
        (lambda _: httpx.Response(502, text="<html>"), "502: sin explicación"),
        (lambda _: httpx.Response(200, json=[1]), "200: sin explicación"),
        (
            lambda _: httpx.Response(403, json={"ok": False, "description": "bot was blocked"}),
            "403: bot was blocked",
        ),
    ],
)
def test_si_no_llega_se_sabe_por_que_y_sin_la_clave(
    responder: Callable[[httpx.Request], httpx.Response], motivo: str
) -> None:
    telegram = bot(responder)
    with pytest.raises(NoEntregado, match=motivo) as fallo:
        telegram.enviar("Hola")
    # Tampoco si alguien escribe el error entero, con lo que lo ha provocado
    assert "SECRETO" not in "".join(traceback.format_exception(fallo.value))
    assert not telegram.contesta()


def test_quien_ha_escrito_al_bot() -> None:
    novedades = [
        {"update_id": 1, "message": {"chat": {"id": 42, "first_name": "Ada"}}},
        {"update_id": 2, "message": {"chat": {"id": 42, "first_name": "Ada"}}},
        {"update_id": 3, "edited_message": {"chat": {"id": 7}}},
        {"update_id": 4, "message": {"chat": {"id": -5, "title": "Grupo"}}},
    ]
    respuesta = httpx.Response(200, json={"ok": True, "result": novedades})
    assert bot(lambda _: respuesta).conversaciones() == {"42": "Ada", "-5": "Grupo"}
