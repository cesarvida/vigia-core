"""La cartera entera, lista para la prueba de estrés.

Junta lo que ya saben leer las fotos (``vigia.indexer.fotografiar``): las posiciones, de la base de
datos; los precios de los oráculos y las reglas, del nodo, cada protocolo en su bloque; y lo que
vale en dólares lo prestado en Morpho, de DefiLlama. Se lee una vez y después se prueba con tantos
saltos de precio como haga falta, sin volver a preguntar nada.

Un salto es un diccionario de token a puntos básicos (``{WETH: -2000}``: el WETH cae un 20 %), igual
para los dos protocolos. Los resultados van en dólares, **a los precios de después del salto**.

- **Morpho:** cada mercado por separado, del que más debe al que menos. Solo los de fiar.
- **Aave:** un único bloque. Cada cuenta responde con todo lo suyo, y no se puede partir por activo.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property

from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import bloques, fotografiar
from vigia.indexer.fotografiar import CuentasAave, DatosAave, DatosMorpho, PosicionesMorpho
from vigia.precios import ClienteDefiLlama
from vigia.risk import estres, fotos
from vigia.risk.fotos import USD_AAVE
from vigia.risk.salud import PUNTOS_BASICOS
from vigia.rpc import LlamarLote

type Cambios = Mapping[bytes, int]
"""Token → salto de su precio, en puntos básicos. Los que no están no cambian."""


@dataclass(frozen=True)
class Resultado:
    """En dólares, a los precios de después del salto."""

    deuda: float
    en_riesgo: float
    incobrable: float


@dataclass(frozen=True)
class Mercado:
    """Un mercado de Morpho con sus posiciones con deuda."""

    id: bytes
    nombre: str  # garantía/prestado
    garantia: bytes
    prestado: bytes
    posiciones: Sequence[estres.Posicion]
    precio: int  # del oráculo
    lltv: int  # en WAD
    decimales: int  # del token prestado
    usd: float  # lo que vale una unidad entera del token prestado

    def estres(self, cambios: Cambios) -> Resultado:
        de_garantia, de_prestado = cambios.get(self.garantia, 0), cambios.get(self.prestado, 0)
        precio = estres.precio_relativo(self.precio, de_garantia, de_prestado)
        unidad = self.usd * (1 + de_prestado / PUNTOS_BASICOS) / 10**self.decimales
        return Resultado(
            sum(deuda for _, deuda in self.posiciones) * unidad,
            estres.deuda_en_riesgo(self.posiciones, precio, self.lltv) * unidad,
            estres.deuda_incobrable(self.posiciones, precio, self.lltv) * unidad,
        )

    @cached_property
    def deuda(self) -> float:
        """En dólares, hoy."""
        return self.estres({}).deuda


@dataclass(frozen=True)
class Fuera:
    """Un mercado de Morpho que no se puede calcular. Su deuda no está en ningún total."""

    nombre: str  # garantía/prestado
    motivo: str
    posiciones: int
    deuda: float | None  # en unidades del token prestado; None si no se saben sus decimales
    usd: float | None  # la misma, en dólares; None si no se sabe


@dataclass(frozen=True)
class Aave:
    """Todas las cuentas de Aave con deuda."""

    cuentas: CuentasAave
    datos: DatosAave

    def estres(self, cambios: Cambios) -> Resultado:
        d = self.datos
        precios = estres.precios_tras(d.precios, cambios)
        saldos = [
            fotos.saldos_aave(lista, d.indices, precios, d.reglas, self.cuentas.bloque)
            for lista in self.cuentas.cuentas.values()
        ]
        return Resultado(
            sum(s.valor_deuda for cuenta in saldos for s in cuenta) / USD_AAVE,
            estres.deuda_en_riesgo_aave(saldos) / USD_AAVE,
            estres.deuda_incobrable_aave(saldos) / USD_AAVE,
        )


@dataclass(frozen=True)
class Cartera:
    mercados: Sequence[Mercado]  # de más a menos deuda
    aave: Aave
    bloque_morpho: int
    bloque_aave: int
    ts: int  # hora Unix del más antiguo de los dos bloques
    fuera: Sequence[Fuera]
    desajustes: int  # mercados cuya deuda no coincide con la del contrato: pueden faltar eventos


def _a_bytes(direccion: str) -> bytes:
    return bytes.fromhex(direccion.removeprefix("0x"))


def _garantia(params: str) -> bytes:
    """El token de garantía: la segunda palabra del struct MarketParams, en hexadecimal."""
    return bytes.fromhex(params[64:128])[12:]


def mercados(
    m: PosicionesMorpho, d: DatosMorpho, simbolos: Mapping[bytes, str]
) -> tuple[list[Mercado], list[Fuera]]:
    """Los mercados que se pueden calcular, del que más debe al que menos, y los que no."""
    por_mercado: defaultdict[bytes, list[estres.Posicion]] = defaultdict(list)
    for p in m.posiciones:
        por_mercado[p.mercado].append((p.garantia, d.al_dia[p.mercado].de(p.participaciones)))
    lista: list[Mercado] = []
    fuera: list[Fuera] = []
    for x, posiciones in por_mercado.items():
        precio, decimales = d.precios[x], m.decimales[x][1]
        usd = d.usd.get(m.prestado[x])
        garantia, prestado = _garantia(m.params[x][1]), _a_bytes(m.prestado[x])
        nombre = "/".join(simbolos.get(t) or f"0x{t.hex()[:6]}" for t in (garantia, prestado))
        if precio is None or decimales is None or usd is None:
            if precio is None:
                motivo = "oráculo roto"
            else:
                motivo = "sin decimales" if decimales is None else "sin precio en dólares"
            unidades = None
            if decimales is not None:
                unidades = sum(deuda for _, deuda in posiciones) / 10.0**decimales
            en_usd = None if unidades is None or usd is None else unidades * usd
            fuera.append(Fuera(nombre, motivo, len(posiciones), unidades, en_usd))
            continue
        lista.append(
            Mercado(x, nombre, garantia, prestado, posiciones, precio, d.lltv[x], decimales, usd)
        )
    return sorted(lista, key=lambda y: y.deuda, reverse=True), fuera


def leer(con: Conexion, llamar: LlamarLote, cliente: ClienteDefiLlama | None = None) -> Cartera:
    """La cartera en el último bloque sumado de cada protocolo. Solo lee."""
    morpho, cuentas = fotografiar.leer(con)
    de_tokens = con.execute(
        "SELECT address, symbol FROM tokens WHERE chain_id = %s AND symbol IS NOT NULL", (BASE,)
    ).fetchall()
    simbolos = {_a_bytes(token): simbolo for token, simbolo in de_tokens}
    horas = bloques.lector_rpc(llamar)([morpho.bloque, cuentas.bloque])
    d = fotografiar.datos_morpho(morpho, horas[morpho.bloque], llamar, cliente)
    lista, fuera = mercados(morpho, d, simbolos)
    return Cartera(
        lista,
        Aave(cuentas, fotografiar.datos_aave(cuentas, llamar)),
        morpho.bloque,
        cuentas.bloque,
        min(horas.values()),
        fuera,
        d.desajustes,
    )
