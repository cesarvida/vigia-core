"""Qué mercados de Morpho son de fiar.

Cualquiera puede crear un mercado con un token inventado y un oráculo que diga que vale una fortuna.
Sumando todos los mercados sin mirar, en Base se deberían 150.000 millones de dólares; de verdad son
unos 1.300. Un mercado es de fiar si cumple todo esto:

1. Sus dos tokens dicen cuántos decimales tienen y cuántos existen.
2. No tiene más garantía ni más deuda que tokens existen.
3. Los dos tokens tienen un precio fiable en DefiLlama.
4. Su garantía vale más que su deuda. Si no, está en quiebra: nadie va a devolver ni a liquidar
   nada, pero los intereses se siguen sumando a una deuda que no se va a cobrar.

El resultado se guarda en ``markets.status`` y solo vale para hoy. Para estudiar el pasado hay que
mirar los precios de entonces: descartar un token porque hoy ya no vale nada sería hacer trampa.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from vigia import bd, precios, tokens
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.precios import CONFIANZA_MINIMA, ClienteDefiLlama, Precio
from vigia.rpc import LlamarLote
from vigia.tokens import Token

OK = "ok"
TOKEN_RARO = "token raro"
IMPOSIBLE = "cantidades imposibles"
SIN_PRECIO = "sin precio fiable"
EN_QUIEBRA = "en quiebra"


@dataclass(frozen=True)
class Parte:
    """La deuda o la garantía de un mercado, sumando las de todos sus usuarios."""

    cantidad: int  # en unidades mínimas
    token: Token
    precio: Precio | None

    @property
    def usd(self) -> float:
        """Cuánto vale, o 0 si no se sabe."""
        if self.token.decimales is None or self.precio is None:
            return 0.0
        return self.cantidad / 10.0**self.token.decimales * self.precio.usd


@dataclass(frozen=True)
class Mercado:
    id: str
    deuda: Parte
    garantia: Parte

    @property
    def estado(self) -> str:
        partes = (self.deuda, self.garantia)
        if any(p.token.decimales is None or p.token.suministro is None for p in partes):
            return TOKEN_RARO
        if any(p.cantidad > (p.token.suministro or 0) for p in partes):
            return IMPOSIBLE
        if any(p.precio is None or p.precio.confianza < CONFIANZA_MINIMA for p in partes):
            return SIN_PRECIO
        if self.garantia.usd < self.deuda.usd:
            return EN_QUIEBRA
        return OK


def _leer_mercados(
    con: Conexion, llamar: LlamarLote, cliente: ClienteDefiLlama | None
) -> list[Mercado]:
    with bd.mismo_instante(con):
        filas = con.execute(
            "SELECT m.market_id, m.loan_token, m.collateral_token,"
            " coalesce(d.borrow_assets, 0), coalesce(g.total, 0)"
            " FROM markets AS m"
            " LEFT JOIN morpho.market_state AS d"
            "  ON d.chain_id = m.chain_id AND m.market_id = '0x' || encode(d.id, 'hex')"
            " LEFT JOIN (SELECT chain_id, id, sum(collateral) AS total FROM morpho.position_state"
            "  GROUP BY chain_id, id) AS g"
            "  ON g.chain_id = m.chain_id AND m.market_id = '0x' || encode(g.id, 'hex')"
            " WHERE m.chain_id = %s AND m.protocol = 'morpho' ORDER BY m.market_id",
            (BASE,),
        ).fetchall()
    direcciones = {d for _, prestado, garantia, *_ in filas for d in (prestado, garantia)}
    por_direccion = {t.direccion: t for t in tokens.leer_tokens(llamar, direcciones)}
    en_dolares = precios.precios_actuales(direcciones, cliente=cliente)
    if filas and not en_dolares:
        raise RuntimeError("DefiLlama no ha dado ningún precio")

    def parte(cantidad: int, direccion: str) -> Parte:
        return Parte(int(cantidad), por_direccion[direccion], en_dolares.get(direccion))

    return [
        Mercado(m, parte(deuda, prestado), parte(total, garantia))
        for m, prestado, garantia, deuda, total in filas
    ]


def revisar(
    con: Conexion, llamar: LlamarLote, cliente: ClienteDefiLlama | None = None
) -> Sequence[Mercado]:
    """Revisa todos los mercados y guarda su estado y los datos de sus tokens.

    Necesita la deuda y la garantía de cada uno: ``morpho_posiciones.avanzar``.
    """
    mercados = _leer_mercados(con, llamar, cliente)
    lista = {p.token for m in mercados for p in (m.deuda, m.garantia)}
    with con.transaction(), con.cursor() as cur:
        cur.executemany(
            "INSERT INTO tokens (chain_id, address, symbol, decimals, total_supply)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (chain_id, address) DO UPDATE SET"
            " symbol = EXCLUDED.symbol, decimals = EXCLUDED.decimals,"
            " total_supply = EXCLUDED.total_supply, updated_at = now()",
            [(BASE, t.direccion, t.simbolo, t.decimales, t.suministro) for t in lista],
        )
        cur.executemany(
            "UPDATE markets SET status = %s, status_at = now()"
            " WHERE chain_id = %s AND protocol = 'morpho' AND market_id = %s"
            " AND status IS DISTINCT FROM %s",
            [(m.estado, BASE, m.id, m.estado) for m in mercados],
        )
    return mercados
