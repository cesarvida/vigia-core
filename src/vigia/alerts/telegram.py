"""Enviar mensajes con un bot de Telegram (https://core.telegram.org/bots/api).

La dirección de cada petición lleva la clave del bot: por eso ningún error de aquí la incluye.
"""

from typing import Any

import httpx

URL = "https://api.telegram.org"

LARGO_MAXIMO = 4096
"""Caracteres que admite un mensaje."""


class NoEntregado(Exception):
    """El mensaje no ha llegado: no hay red, o Telegram lo ha rechazado."""


class Telegram:
    """Un bot que escribe siempre en la misma conversación.

    Un bot no puede empezar una conversación: antes hay que escribirle. ``transport`` solo se cambia
    en los tests, para no usar la red.
    """

    def __init__(
        self, clave: str, chat: str = "", transport: httpx.BaseTransport | None = None
    ) -> None:
        self.chat = chat
        self.http = httpx.Client(base_url=f"{URL}/bot{clave}/", timeout=20, transport=transport)

    def _pedir(self, metodo: str, **datos: Any) -> Any:
        try:
            r = self.http.post(metodo, json=datos)
        except httpx.HTTPError as e:
            raise NoEntregado(f"Telegram no contesta ({type(e).__name__})") from None
        try:
            cuerpo = r.json()
        except ValueError:
            cuerpo = None
        if not isinstance(cuerpo, dict) or cuerpo.get("ok") is not True:
            motivo = cuerpo.get("description") if isinstance(cuerpo, dict) else "sin explicación"
            raise NoEntregado(f"Telegram respondió {r.status_code}: {motivo}")
        return cuerpo["result"]

    def enviar(self, texto: str) -> None:
        """Envía un mensaje, o lanza ``NoEntregado``."""
        self._pedir("sendMessage", chat_id=self.chat, text=texto[:LARGO_MAXIMO])

    def contesta(self) -> bool:
        """¿Hay conexión con Telegram? No envía nada."""
        try:
            self._pedir("getMe")
        except NoEntregado:
            return False
        return True

    def conversaciones(self) -> dict[str, str]:
        """Quién ha escrito al bot en las últimas 24 horas: identificador → nombre."""
        chats = [u["message"]["chat"] for u in self._pedir("getUpdates") if "message" in u]
        return {str(c["id"]): c.get("first_name") or c.get("title") or "" for c in chats}
