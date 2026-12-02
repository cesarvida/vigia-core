"""Metadatos de tokens ERC-20: decimales y símbolo, leídos del propio contrato.

En la blockchain no hay decimales: los importes son enteros en «unidades mínimas» y cada token
dice con ``decimals()`` cuántas cifras son decimales (USDC 6, cbBTC 8, WETH 18). Sin ese dato
no se puede pasar ningún importe a unidades reales ni a dólares.

Se leen con ``eth_call``: una llamada de solo lectura a una función del contrato. Lo que se
envía es el «selector» de la función (los 4 primeros bytes del hash Keccak de su firma):
- ``decimals()`` → 0x313ce567
- ``symbol()``   → 0x95d89b41
"""

from collections.abc import Iterable

import polars as pl

from vigia.rpc import LlamarLote, Respuesta

SELECTOR_DECIMALS = "0x313ce567"
SELECTOR_SYMBOL = "0x95d89b41"

ESQUEMA = {"direccion": pl.String, "simbolo": pl.String, "decimales": pl.Int64}


def decodificar_texto(resultado: str) -> str | None:
    """Decodifica lo que devuelve ``symbol()``.

    Casi todos los tokens devuelven un ``string`` ABI: [posición][longitud][bytes…].
    Algunos antiguos (como MKR) devuelven un ``bytes32`` fijo relleno de ceros.
    """
    cuerpo = resultado.removeprefix("0x")
    try:
        if len(cuerpo) >= 128:
            inicio = int(cuerpo[:64], 16) * 2
            longitud = int(cuerpo[inicio : inicio + 64], 16)
            crudo = bytes.fromhex(cuerpo[inicio + 64 : inicio + 64 + longitud * 2])
        elif len(cuerpo) == 64:
            crudo = bytes.fromhex(cuerpo).rstrip(b"\x00")
        else:
            return None
    except ValueError:
        return None
    texto = crudo.decode("utf-8", errors="replace").strip()
    return texto or None


def _entero(res: Respuesta) -> int | None:
    valor = res.get("result")
    if res.get("error") or not valor or valor == "0x":
        return None
    return int(valor, 16)


def _texto(res: Respuesta) -> str | None:
    valor = res.get("result")
    if res.get("error") or not valor or valor == "0x":
        return None
    return decodificar_texto(valor)


def leer_tokens(llamar: LlamarLote, direcciones: Iterable[str]) -> pl.DataFrame:
    """Decimales y símbolo de cada token. Si un contrato no responde, deja el valor vacío."""
    lista = sorted({d.lower() for d in direcciones})
    llamadas = [
        ("eth_call", [{"to": d, "data": selector}, "latest"])
        for d in lista
        for selector in (SELECTOR_DECIMALS, SELECTOR_SYMBOL)
    ]
    respuestas = llamar(llamadas)
    filas = [
        {
            "direccion": d,
            "decimales": _entero(respuestas[2 * i]),
            "simbolo": _texto(respuestas[2 * i + 1]),
        }
        for i, d in enumerate(lista)
    ]
    return pl.DataFrame(filas, schema=ESQUEMA)
