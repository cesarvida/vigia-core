"""Muchas lecturas de contratos en una sola llamada al nodo, con Multicall3.

Multicall3 es un contrato público que hace de recadero: se le da una lista de lecturas, las hace
todas y devuelve las respuestas juntas. Para el nodo es una sola ``eth_call``. Alchemy cobra por
llamada (26 unidades), así que 200 lecturas cuestan lo mismo que una.

Si un contrato falla, su respuesta es None y las demás salen bien. Uno malintencionado puede ir más
allá y tumbar el lote entero (gastando todo el gas o devolviendo datos enormes): entonces el lote
se parte en dos y se repite, hasta dejarlo solo.
"""

from collections.abc import Sequence

from vigia.indexer import abi
from vigia.rpc import Llamada, LlamarLote

DIRECCION = "0xcA11bde05977b3631167028862bE2a173976CA11"
AGGREGATE3 = abi.selector("aggregate3((address,bool,bytes)[])")

Lectura = tuple[str, str]
"""(contrato, datos de la llamada), los dos en hexadecimal."""


def _bytes(hexadecimal: str) -> bytes:
    return bytes.fromhex(hexadecimal.removeprefix("0x"))


def codificar(lecturas: Sequence[Lectura]) -> str:
    """Datos de la llamada a ``aggregate3``, en hexadecimal.

    Las listas y los datos de longitud variable se codifican así: primero, en qué posición empieza
    cada elemento; después, los elementos.
    """

    def palabra(n: int) -> bytes:
        return n.to_bytes(32, "big")

    elementos = []
    for contrato, datos in lecturas:
        crudo = _bytes(datos)
        elementos.append(
            _bytes(contrato).rjust(32, b"\0")
            + palabra(1)  # se permite que falle
            + palabra(96)  # los datos empiezan tras estas tres palabras
            + palabra(len(crudo))
            + crudo
            + bytes(-len(crudo) % 32)  # relleno hasta completar una palabra
        )
    posiciones = []
    siguiente = 32 * len(elementos)
    for elemento in elementos:
        posiciones.append(palabra(siguiente))
        siguiente += len(elemento)
    lista = palabra(len(elementos)) + b"".join(posiciones) + b"".join(elementos)
    return AGGREGATE3 + (palabra(32) + lista).hex()


def decodificar(resultado: str, n: int) -> list[str | None]:
    """Lo que devuelve ``aggregate3`` a ``n`` lecturas: una lista de (¿salió bien?, datos)."""
    crudo = _bytes(resultado)

    def trozo(inicio: int, longitud: int) -> bytes:
        if inicio + longitud > len(crudo):
            raise ValueError("Respuesta de Multicall3 cortada")
        return crudo[inicio : inicio + longitud]

    def entero(inicio: int) -> int:
        return int.from_bytes(trozo(inicio, 32), "big")

    lista = entero(0) + 32
    if entero(lista - 32) != n:
        raise ValueError(f"Multicall3 devolvió {entero(lista - 32)} respuestas a {n} lecturas")
    respuestas: list[str | None] = []
    for i in range(n):
        elemento = lista + entero(lista + 32 * i)
        datos = elemento + entero(elemento + 32)
        contenido = trozo(datos + 32, entero(datos))
        respuestas.append("0x" + contenido.hex() if entero(elemento) else None)
    return respuestas


def leer(
    llamar: LlamarLote, lecturas: Sequence[Lectura], bloque: int | None = None, lote: int = 200
) -> list[str | None]:
    """Respuesta de cada lectura en ``bloque`` (o en el último), o None si el contrato falla.

    Ojo: una dirección sin contrato no falla, responde «0x».
    """
    momento = "latest" if bloque is None else hex(bloque)

    def llamada(tramo: Sequence[int]) -> Llamada:
        datos = codificar([lecturas[i] for i in tramo])
        return "eth_call", [{"to": DIRECCION, "data": datos}, momento]

    respuestas: list[str | None] = [None] * len(lecturas)
    tramos = [range(i, min(i + lote, len(lecturas))) for i in range(0, len(lecturas), lote)]
    nodo_comprobado = False
    while tramos:
        fallidos = []
        for tramo, r in zip(tramos, llamar([llamada(t) for t in tramos]), strict=True):
            if r.get("error") or not r.get("result") or r["result"] == "0x":
                fallidos.append(tramo)
                continue
            for i, valor in zip(tramo, decodificar(r["result"], len(tramo)), strict=True):
                respuestas[i] = valor
        if fallidos and not nodo_comprobado:
            # ¿Es culpa de un contrato o es que el nodo no tiene ese bloque? Con una lista vacía,
            # Multicall3 siempre responde.
            [prueba] = llamar([llamada([])])
            if prueba.get("error") or not prueba.get("result") or prueba["result"] == "0x":
                raise RuntimeError(f"El nodo no puede leer el bloque {momento}: {prueba}")
            nodo_comprobado = True
        # Un tramo de una sola lectura no se puede partir más: se queda en None.
        tramos = [
            mitad for t in fallidos if len(t) > 1 for mitad in (t[: len(t) // 2], t[len(t) // 2 :])
        ]
    return respuestas


def leer_todas(
    llamar: LlamarLote,
    lecturas: Sequence[Lectura],
    bloque: int | None = None,
    palabras_min: int = 1,
) -> list[str]:
    """Como ``leer``, para contratos de confianza: da error si falla alguno.

    También si responde con menos de ``palabras_min`` palabras de 32 bytes.
    """
    respuestas = []
    for (contrato, _), r in zip(lecturas, leer(llamar, lecturas, bloque), strict=True):
        if r is None or len(r) < 2 + 64 * palabras_min:
            raise RuntimeError(f"El contrato {contrato} no respondió")
        respuestas.append(r)
    return respuestas
