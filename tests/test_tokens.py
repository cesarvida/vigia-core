import pytest
from ayudas import nodo_falso, palabra, siempre, texto_abi

from vigia import tokens
from vigia.tokens import Token

A = "0x" + "aa" * 20
MUERTO = "0x" + "dd" * 20


def test_decodifica_texto_abi() -> None:
    assert tokens.decodificar_texto(texto_abi("USDC")) == "USDC"


def test_decodifica_bytes32_antiguo() -> None:
    assert tokens.decodificar_texto("0x" + b"MKR".ljust(32, b"\x00").hex()) == "MKR"


def test_texto_ilegible_da_none() -> None:
    posicion_imposible = "0x" + "f" * 128
    for respuesta in ("0x1234", "0x", posicion_imposible, texto_abi(""), texto_abi("\x00\x07")):
        assert tokens.decodificar_texto(respuesta) is None


@pytest.mark.parametrize(
    ("simbolo", "limpio"),
    [
        ("US\x00DC", "USDC"),
        ("\u202eCDSU", "CDSU"),  # «escribe de derecha a izquierda»: en pantalla se leería USDC
        ("U\u200bSDC\n", "USDC"),  # espacio invisible y salto de línea
        ("\x1b[31mROJO", "[31mROJO"),  # orden para cambiar el color de la consola
        ("USD₮0", "USD₮0"),  # los caracteres normales de otros idiomas se quedan
        ("A" * 500, "A" * 32),
    ],
)
def test_limpia_los_simbolos(simbolo: str, limpio: str) -> None:
    assert tokens.decodificar_texto(texto_abi(simbolo)) == limpio


def contratos(direccion: str, datos: str) -> str | None:
    if direccion == MUERTO:
        return None
    return {
        tokens.SELECTOR_DECIMALS: "0x" + palabra(6),
        tokens.SELECTOR_SYMBOL: texto_abi("USDC"),
        tokens.SELECTOR_TOTAL_SUPPLY: "0x" + palabra(10**12),
    }[datos]


def test_leer_tokens() -> None:
    leidos = tokens.leer_tokens(nodo_falso(contratos), [A.upper().replace("0X", "0x"), A, MUERTO])
    assert leidos == [Token(A, "USDC", 6, 10**12), Token(MUERTO, None, None, None)]


@pytest.mark.parametrize("respuesta", ["0x", "0x06", "0x" + palabra(37), "0x" + "f" * 64])
def test_decimales_imposibles(respuesta: str) -> None:
    """Con 255 decimales, 10^255 desbordaría las cuentas."""
    [token] = tokens.leer_tokens(nodo_falso(siempre(respuesta)), [A])
    assert token.decimales is None
