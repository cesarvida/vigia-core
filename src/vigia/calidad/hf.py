"""El factor de salud (HF) de las fotos, y la garantía de Morpho, contra los contratos.

Se comprueba una muestra de la foto completa del día en el bloque de la foto. Aave da el HF. Morpho
no, pero no deja retirar la garantía que hace falta: probando cuánta deja se sabe entre qué valores
está, sin usar nuestra fórmula. Son simulaciones (``eth_call``): no se firma ni se cambia nada.
"""

import math
from collections.abc import Mapping, Sequence

from vigia.bd import Conexion
from vigia.calidad.base import Control, Dia
from vigia.calidad.fotos import completa
from vigia.config import BASE
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import abi, morpho
from vigia.indexer import morpho_posiciones as MP
from vigia.indexer.fotografiar import MINIMO_CADA_HORA
from vigia.risk import salud
from vigia.rpc import Llamada, LlamarLote, Respuesta

MUESTRA = 100
"""Posiciones de cada protocolo. La mitad, al borde: son pocas, y donde más cuesta un error."""

AL_BORDE = 1.1
"""HF por debajo del que una posición está cerca de liquidarse."""

TOLERANCIA = 0.001
"""Diferencia relativa admitida en el HF: un 0,1 %."""

DEUDA_MINIMA_MORPHO = 10.0
"""Dólares. Con unos céntimos, lo que redondea el contrato pesa más que la tolerancia."""

MISMA_GARANTIA = 1e-9
"""Diferencia relativa admitida en la garantía: solo lo que redondea la coma flotante."""

RETIRAR = abi.selector(
    "withdrawCollateral((address,address,address,address,uint256),uint256,address,address)"
)
FALTA_GARANTIA = "insufficient collateral"
"""El error de Morpho cuando lo que queda no cubre la deuda (``ErrorsLib.sol``)."""

# El orden de un hash es un sorteo que se puede repetir: mismo bloque, misma muestra. Se numeran
# aparte las que están al borde y las demás: van primero las 50 primeras de cada grupo y, si en uno
# no hay tantas, se completa con el otro. Las que no tienen precio en dólares se quedan fuera: no se
# sabe si deben céntimos
_MUESTRA = """
SELECT market_id, address, hf, garantia FROM (
  SELECT market_id, address, hf, garantia, sorteo,
         row_number() OVER (PARTITION BY al_borde ORDER BY sorteo) AS puesto
  FROM (
    SELECT p.market_id, p.address, s.hf, s.collateral * 10.0::float8 ^ t.decimals AS garantia,
           md5(s.block::text || p.market_id || p.address) AS sorteo,
           coalesce(s.hf < %(borde)s AND s.debt_usd >= %(minimo_hora)s, false) AS al_borde
    FROM positions_snapshot AS s
    JOIN positions AS p ON p.id = s.position_id
    LEFT JOIN markets AS m USING (chain_id, protocol, market_id)
    LEFT JOIN tokens AS t ON t.chain_id = m.chain_id AND t.address = m.collateral_token
    WHERE s.ts = %(ts)s AND p.chain_id = %(red)s AND p.protocol = %(protocolo)s
      AND s.debt_usd >= %(deuda_minima)s) AS f) AS g
ORDER BY puesto > %(cuantas)s / 2, sorteo LIMIT %(cuantas)s
"""

Fotografiada = tuple[bytes, bytes, float | None, float | None]
"""(mercado, dirección, HF guardado, garantía guardada en unidades mínimas). En Aave, la garantía va
vacía: una cuenta mezcla varios tokens. El HF nunca debería estarlo (``fotografiar``)."""


def contra_los_contratos(con: Conexion, llamar: LlamarLote, d: Dia) -> list[Control]:
    """El HF guardado en la foto completa del día, contra los contratos en el bloque de la foto."""
    return [
        _morpho(llamar, MP.parametros(con), *_muestra(con, d, "morpho", DEUDA_MINIMA_MORPHO)),
        _aave(llamar, *_muestra(con, d, "aave", 0.0)),
    ]


def _muestra(
    con: Conexion, d: Dia, protocolo: str, deuda_minima: float
) -> tuple[int, list[Fotografiada]]:
    """El bloque de la foto completa y algunas de sus posiciones, al azar."""
    foto = completa(con, d, protocolo)
    if foto is None:
        return d.ultimo, []
    ts, bloque = foto
    buscar = {
        "red": BASE,
        "protocolo": protocolo,
        "ts": ts,
        "minimo_hora": MINIMO_CADA_HORA,
        "deuda_minima": deuda_minima,
        "borde": AL_BORDE,
        "cuantas": MUESTRA,
    }
    filas = con.execute(_MUESTRA, buscar).fetchall()
    return bloque, [(bytes.fromhex(m[2:]), bytes.fromhex(u[2:]), *resto) for m, u, *resto in filas]


def _aave(llamar: LlamarLote, bloque: int, muestra: Sequence[Fotografiada]) -> Control:
    fallos = []
    if muestra:
        cadena = AP.leer_salud(llamar, [u for _, u, _, _ in muestra], bloque)
        for (_, u, hf, _), entero in zip(muestra, cadena, strict=True):
            contrato = entero / salud.WAD
            if hf is None:
                fallos.append(f"0x{u.hex()}: sin HF en la foto, {contrato:.6g} en el contrato")
            elif abs(hf - contrato) >= TOLERANCIA * contrato and hf != contrato:
                fallos.append(f"0x{u.hex()}: HF {hf:.6g} en la foto, {contrato:.6g} en el contrato")
    return Control("Aave: HF de la foto completa", len(muestra), fallos)


def _morpho(
    llamar: LlamarLote,
    params: Mapping[bytes, tuple[bytes, str]],
    bloque: int,
    muestra: Sequence[Fotografiada],
) -> Control:
    """Morpho no da el HF: se le pregunta cuánta garantía deja retirar.

    El HF es proporcional a la garantía, y con ``garantía / HF`` valdría justo 1. Si el de la foto
    es bueno, dejando un 0,1 % más que eso el contrato acepta la retirada, y dejando un 0,1 % menos
    la rechaza. Muy cerca de 1 no hay margen para dejar un 0,1 % más: se retira una sola unidad, que
    basta para ver que el contrato la da por sana. Con un HF menor que 1 no hay nada que se pueda
    retirar: solo se ve que el contrato también la da por liquidable, no cuánto.
    """
    pares = [(m, u) for m, u, _, _ in muestra]
    contrato = MP.leer_posiciones(llamar, pares, bloque) if muestra else []
    fallos: list[str] = []
    llamadas: list[Llamada] = []
    preguntas: list[tuple[str, float, bool]] = []  # posición, HF y si tiene que aceptar

    for (m, u, hf, en_la_foto), (_, garantia) in zip(muestra, contrato, strict=True):
        quien = f"mercado 0x{m.hex()}, 0x{u.hex()}"
        if en_la_foto is None or abs(en_la_foto - garantia) > garantia * MISMA_GARANTIA:
            fallos.append(f"{quien}: garantía {en_la_foto} en la foto, {garantia} en el contrato")
        if hf is None:
            fallos.append(f"{quien}: sin HF en la foto")
            continue
        if garantia == 0:
            if hf != 0:
                fallos.append(f"{quien}: HF {hf:.6g} en la foto, sin garantía en el contrato")
            continue
        justa = garantia / hf if hf else math.inf
        de_mas = math.ceil(justa * (1 + TOLERANCIA)) if hf else garantia
        de_menos = math.floor(justa * (1 - TOLERANCIA)) if hf else garantia
        if hf >= 1:
            de_mas = min(de_mas, garantia - 1)
        for queda, acepta in ((de_mas, True), (min(de_menos, garantia - 1), False)):
            if queda < garantia:
                llamadas.append(_retirar(params[m][1], u, garantia - queda, bloque))
                preguntas.append((quien, hf, acepta))

    for (quien, hf, acepta), r in zip(preguntas, llamar(llamadas) if llamadas else [], strict=True):
        if _acepta(r) != acepta:
            sentido = "menor" if acepta else "mayor"
            fallos.append(f"{quien}: HF {hf:.6g} en la foto; según el contrato, es {sentido}")
    return Control("Morpho: HF y garantía de la foto completa", len(muestra), fallos)


def _retirar(struct: str, usuario: bytes, cantidad: int, bloque: int) -> Llamada:
    """Simula que ``usuario`` retira garantía: solo él puede hacerlo, y por eso va en ``from``."""
    direccion = usuario.hex().rjust(64, "0")
    datos = RETIRAR + struct + f"{cantidad:064x}" + direccion * 2
    llamada = {"from": "0x" + usuario.hex(), "to": morpho.DIRECCION, "data": datos}
    return "eth_call", [llamada, hex(bloque)]


def _acepta(r: Respuesta) -> bool:
    """Si a Morpho le parece bien la garantía que queda.

    Primero comprueba la garantía y después envía los tokens. Si falla el envío, la garantía le ha
    parecido bien. Un fallo anterior se nota en la otra pregunta, que espera justo este error.
    """
    error = r.get("error")
    if not error:
        return True
    if "revert" not in str(error):
        raise RuntimeError(f"El nodo no ha podido simular la retirada: {error}")
    return FALTA_GARANTIA not in str(error)
