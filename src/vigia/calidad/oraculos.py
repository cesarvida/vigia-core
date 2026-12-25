"""Oráculos parados: su precio no cambia en todo el día y se aparta del mercado.

El HF se calcula con el precio del oráculo, aunque sea viejo, porque es el que usa el contrato para
liquidar. No es un fallo de nuestros datos, pero hay que saberlo: mientras siga así, una posición en
quiebra puede salir como sana.

No basta con que el precio no cambie. Muchos oráculos lo tienen fijo a propósito, como los de dos
monedas que valen un dólar, y otros no lo actualizan mientras se mueva poco. Por eso se compara
además con el precio de DefiLlama. Los parados que no lo tienen no se pueden comparar, y se dice.
"""

from collections.abc import Callable, Sequence
from typing import NamedTuple

from vigia import precios
from vigia.bd import Conexion
from vigia.calidad.base import Control, Dia
from vigia.config import BASE
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import aave_reservas, fiabilidad
from vigia.indexer import morpho_posiciones as MP
from vigia.indexer.fotografiar import MINIMO_CADA_HORA
from vigia.precios import CONFIANZA_MINIMA, ClienteDefiLlama
from vigia.risk import fotos, salud
from vigia.rpc import LlamarLote

LECTURAS = 9
"""Precios que se leen de cada oráculo: uno cada tres horas, de medianoche a medianoche."""

LEJOS = 0.05
"""Distancia al precio de DefiLlama a partir de la que un oráculo parado es un aviso: un 5 %."""

_MERCADOS = """
SELECT m.market_id, m.loan_token, m.collateral_token, p.decimals, g.decimals,
       g.symbol || '/' || p.symbol
FROM markets AS m
JOIN tokens AS p ON p.chain_id = m.chain_id AND p.address = m.loan_token
JOIN tokens AS g ON g.chain_id = m.chain_id AND g.address = m.collateral_token
WHERE m.chain_id = %s AND m.protocol = 'morpho' AND m.status = %s
"""


class Mirados(NamedTuple):
    """Lo que se ha visto de un protocolo."""

    mirados: int  # se han movido, están rotos o se han podido comparar con el mercado
    avisos: list[str]
    sin_precio: list[str]  # parados, y no se sabe si lejos del mercado


def parados(
    con: Conexion, llamar: LlamarLote, d: Dia, cliente: ClienteDefiLlama | None = None
) -> Control:
    """Los de Aave y los de los mercados de Morpho de fiar que deben 100 $ o más.

    Si no contesta DefiLlama, los de ese protocolo se quedan sin mirar y el control no se aprueba,
    pero no se pierde lo que ya se sepa del otro ni los demás controles del día.
    """
    marcas = [d.antes + (d.ultimo - d.antes) * i // (LECTURAS - 1) for i in range(LECTURAS)]
    mirados, avisos, sin_precio, sin_mirar = 0, list[str](), list[str](), list[str]()
    protocolos: dict[str, Callable[[], Mirados]] = {
        "Morpho": lambda: _morpho(con, llamar, d, marcas, cliente),
        "Aave": lambda: _aave(llamar, d, marcas, cliente),
    }
    for protocolo, mirar in protocolos.items():
        try:
            suyos = mirar()
        except RuntimeError as e:
            sin_mirar.append(f"No se han podido mirar los de {protocolo}: {e}")
            continue
        mirados += suyos.mirados
        avisos += suyos.avisos
        sin_precio += suyos.sin_precio
    if sin_precio:
        lista = ", ".join(sin_precio)
        avisos.append(f"Parados y sin precio de mercado con el que comparar: {lista}")
    return Control("Oráculos parados", mirados, [], avisos, sin_mirar)


def _en_dolares(tokens: set[str], d: Dia, cliente: ClienteDefiLlama | None) -> dict[str, float]:
    """Los precios de DefiLlama de fiar al acabar el día."""
    todos = precios.precios_en(tokens, int(d.fin.timestamp()) - 1, cliente=cliente)
    if tokens and not todos:
        raise RuntimeError("DefiLlama no ha dado ningún precio")
    return {t: p.usd for t, p in todos.items() if p.confianza >= CONFIANZA_MINIMA}


def _aviso(oraculo: float, mercado: float) -> str | None:
    """Lo que hay que decir de un oráculo parado, si está lejos del mercado."""
    lejos = oraculo / mercado - 1
    if abs(lejos) <= LEJOS:
        return None
    sentido = "por encima" if lejos > 0 else "por debajo"
    return f"no ha cambiado en todo el día y está un {abs(lejos):.0%} {sentido} del mercado"


def _morpho(
    con: Conexion,
    llamar: LlamarLote,
    d: Dia,
    marcas: Sequence[int],
    cliente: ClienteDefiLlama | None,
) -> Mirados:
    filas = {
        bytes.fromhex(m[2:]): resto
        for m, *resto in con.execute(_MERCADOS, (BASE, fiabilidad.OK)).fetchall()
    }
    estados = MP.leer_estados(llamar, sorted(filas), d.ultimo)
    con_deuda = {m: f for m, f in filas.items() if estados[m].deuda.activos}
    usd = _en_dolares({t for f in con_deuda.values() for t in f[:2]}, d, cliente)
    # Sin precio de lo prestado (None) no se sabe si deben 100 $: por si acaso, se miran
    deben = {
        m: estados[m].deuda.activos / 10.0 ** f[2] * usd[f[0]] if f[0] in usd else None
        for m, f in con_deuda.items()
    }
    deben = {m: x for m, x in deben.items() if x is None or x >= MINIMO_CADA_HORA}
    params = MP.parametros(con)
    oraculos = {m: MP.oraculo_y_lltv(params[m][1])[0] for m in deben}
    lecturas = [MP.leer_precios(llamar, oraculos, b) for b in marcas]
    avisos, sin_precio = [], []
    for m, dolares in deben.items():
        prestado, garantia, de_prestado, de_garantia, nombre = con_deuda[m]
        serie = [lectura[m] for lectura in lecturas]
        aviso = None
        if (ultimo := serie[-1]) is None:
            aviso = "está roto: nadie puede pedir prestado ni liquidar"
        elif len(set(serie)) > 1:
            continue
        elif prestado not in usd or garantia not in usd:
            sin_precio.append(f"{nombre} (0x{m.hex()})")
        else:
            # price() va en unidades mínimas: se pasa a tokens enteros
            precio = ultimo / salud.ESCALA_ORACULO_MORPHO * 10.0 ** (de_garantia - de_prestado)
            aviso = _aviso(precio, usd[garantia] / usd[prestado])
        if aviso:
            debe = "sin precio en dólares" if dolares is None else f"de {dolares:,.0f} $"
            avisos.append(f"{nombre} (0x{m.hex()}), deuda {debe}: {aviso}")
    return Mirados(len(deben) - len(sin_precio), avisos, sin_precio)


def _aave(
    llamar: LlamarLote, d: Dia, marcas: Sequence[int], cliente: ClienteDefiLlama | None
) -> Mirados:
    ids = aave_reservas.leer_ids(llamar, d.antes)
    activos = sorted(bytes.fromhex(a.removeprefix("0x")) for a in ids.values())
    usd = _en_dolares({"0x" + a.hex() for a in activos}, d, cliente)
    lecturas = [AP.leer_precios(llamar, activos, b) for b in marcas]
    avisos, sin_precio = [], []
    for a in activos:
        nombre = "0x" + a.hex()
        serie = [lectura[a] for lectura in lecturas]
        if len(set(serie)) > 1:
            continue
        if nombre not in usd:
            sin_precio.append(f"Aave, {nombre}")
        elif aviso := _aviso(serie[-1] / fotos.USD_AAVE, usd[nombre]):
            avisos.append(f"Aave, {nombre}: {aviso}")
    return Mirados(len(activos) - len(sin_precio), avisos, sin_precio)
