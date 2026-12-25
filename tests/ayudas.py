"""Piezas comunes a varios tests."""

import importlib.util
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from types import ModuleType

from vigia import multicall
from vigia.calidad import Dia
from vigia.rpc import Llamada, LlamarLote, Respuesta

Contratos = Callable[[str, str], str | None]
"""(dirección, datos) → lo que responde el contrato (hexadecimal con 0x), o None si falla."""


def guion(nombre: str) -> ModuleType:
    """Un archivo de ``scripts/`` como módulo, para llamar a su ``main``."""
    ruta = Path(__file__).parent.parent / "scripts" / f"{nombre}.py"
    especificacion = importlib.util.spec_from_file_location(f"guion_{nombre}", ruta)
    assert especificacion and especificacion.loader
    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    return modulo


def palabra(valor: int | str) -> str:
    """Número o dirección como palabra de 32 bytes, en hexadecimal sin 0x."""
    texto = f"{valor:x}" if isinstance(valor, int) else valor.removeprefix("0x")
    return texto.rjust(64, "0")


def texto_abi(texto: str) -> str:
    """Cómo devuelve un contrato un texto: posición, longitud y contenido con relleno."""
    crudo = texto.encode()
    relleno = bytes(-len(crudo) % 32)
    return "0x" + palabra(32) + palabra(len(crudo)) + (crudo + relleno).hex()


def lecturas_de(datos: str) -> list[multicall.Lectura]:
    """Lo contrario de ``multicall.codificar``: qué lecturas pide una llamada a Multicall3."""
    crudo = bytes.fromhex(datos.removeprefix(multicall.AGGREGATE3))

    def entero(inicio: int) -> int:
        return int.from_bytes(crudo[inicio : inicio + 32], "big")

    lecturas = []
    for i in range(entero(32)):
        elemento = 64 + entero(64 + 32 * i)
        contrato = "0x" + crudo[elemento + 12 : elemento + 32].hex()
        inicio = elemento + entero(elemento + 64)
        contenido = crudo[inicio + 32 : inicio + 32 + entero(inicio)]
        lecturas.append((contrato, "0x" + contenido.hex()))
    return lecturas


def respuesta_multicall(resultados: Sequence[str | None]) -> str:
    """Lo contrario de ``multicall.decodificar``: cómo respondería Multicall3."""
    posiciones, elementos = "", ""
    for r in resultados:
        contenido = (r or "0x").removeprefix("0x")
        posiciones += palabra(32 * len(resultados) + len(elementos) // 2)
        elementos += palabra(int(r is not None)) + palabra(64) + palabra(len(contenido) // 2)
        elementos += contenido + "0" * (-len(contenido) % 64)
    return "0x" + palabra(32) + palabra(len(resultados)) + posiciones + elementos


def siempre(respuesta: str | None) -> Contratos:
    """Contratos que responden todos lo mismo."""
    return lambda _contrato, _datos: respuesta


def nodo_falso(contratos: Contratos, pedidas: list[Llamada] | None = None) -> LlamarLote:
    """Nodo que solo sabe responder a Multicall3. Apunta en ``pedidas`` las llamadas recibidas."""

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        if pedidas is not None:
            pedidas.extend(llamadas)
        respuestas: list[Respuesta] = []
        for metodo, params in llamadas:
            assert (metodo, params[0]["to"]) == ("eth_call", multicall.DIRECCION)
            resultados = [contratos(*lectura) for lectura in lecturas_de(params[0]["data"])]
            respuestas.append({"result": respuesta_multicall(resultados)})
        return respuestas

    return llamar


def nodo_por_bloque(contratos: Callable[[int, str, str], str | None]) -> LlamarLote:
    """Un nodo que guarda el pasado: ``contratos`` recibe también el bloque."""

    def llamar(llamadas: Sequence[Llamada]) -> list[Respuesta]:
        respuestas: list[Respuesta] = []
        for llamada in llamadas:
            bloque = int(llamada[1][1], 16)
            respuestas += nodo_falso(lambda c, d, b=bloque: contratos(b, c, d))([llamada])  # type: ignore[misc]
        return respuestas

    return llamar


HOY = date(2026, 12, 24)


def un_dia(antes: int, ultimo: int) -> Dia:
    """``HOY``, con los bloques que se quiera."""
    return Dia(HOY, antes, ultimo)
