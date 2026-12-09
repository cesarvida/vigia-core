"""Metadatos de tokens ERC-20, leídos del propio contrato: símbolo, decimales y suministro.

En la blockchain no hay decimales: los importes son enteros en «unidades mínimas» y cada token
dice con ``decimals()`` cuántas cifras son decimales (USDC 6, cbBTC 8, WETH 18). Sin ese dato
no se puede pasar ningún importe a unidades reales ni a dólares.

Se leen con ``eth_call``: una llamada de solo lectura a una función del contrato. Lo que se
envía es el «selector» de la función (los 4 primeros bytes del hash Keccak de su firma).

Cualquiera puede crear un token, así que lo que responde no es de fiar: los decimales tienen que ser
razonables y el símbolo se limpia antes de guardarlo.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from vigia import multicall
from vigia.rpc import LlamarLote

SELECTOR_DECIMALS = "0x313ce567"
SELECTOR_SYMBOL = "0x95d89b41"
SELECTOR_TOTAL_SUPPLY = "0x18160ddd"

MAX_DECIMALES = 36
"""Casi todos los tokens tienen 6, 8 o 18. El estándar permite hasta 255, pero nadie los usa."""
MAX_SIMBOLO = 32


@dataclass(frozen=True)
class Token:
    """Un dato vacío (None) es que el contrato no lo da o da uno imposible."""

    direccion: str
    simbolo: str | None
    decimales: int | None
    suministro: int | None  # cuántas unidades mínimas existen


def decodificar_texto(resultado: str) -> str | None:
    """Decodifica lo que devuelve ``symbol()``.

    Casi todos los tokens devuelven un ``string`` ABI: [posición][longitud][bytes…].
    Algunos antiguos (como MKR) devuelven un ``bytes32`` fijo relleno de ceros.

    Quita los caracteres que no se ven: los hay que cambian el sentido de la escritura y harían que
    en pantalla se leyera otra cosa.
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
    visible = "".join(c for c in crudo.decode("utf-8", errors="ignore") if c.isprintable())
    return visible.strip()[:MAX_SIMBOLO] or None


def _entero(resultado: str | None) -> int | None:
    """Primer número de 32 bytes de la respuesta de un contrato."""
    if resultado is None or len(resultado) < 66:
        return None
    return int(resultado[2:66], 16)


def leer_tokens(
    llamar: LlamarLote, direcciones: Iterable[str], bloque: int | None = None
) -> list[Token]:
    """Metadatos de cada token, por orden de dirección."""
    lista = sorted({d.lower() for d in direcciones})
    selectores = (SELECTOR_SYMBOL, SELECTOR_DECIMALS, SELECTOR_TOTAL_SUPPLY)
    respuestas = iter(multicall.leer(llamar, [(d, s) for d in lista for s in selectores], bloque))
    tokens = []
    for direccion in lista:
        simbolo, decimales, suministro = (next(respuestas) for _ in selectores)
        n = _entero(decimales)
        tokens.append(
            Token(
                direccion=direccion,
                simbolo=decodificar_texto(simbolo) if simbolo else None,
                decimales=n if n is not None and n <= MAX_DECIMALES else None,
                suministro=_entero(suministro),
            )
        )
    return tokens
