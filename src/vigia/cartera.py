"""La cartera entera, lista para la prueba de estrés.

Junta lo que ya saben leer las fotos (``vigia.indexer.fotografiar``): las posiciones, de la base de
datos; los precios de los oráculos y las reglas, del nodo, cada protocolo en su bloque; y lo que
vale en dólares lo prestado en Morpho, de DefiLlama. Se lee una vez y después se prueba con tantos
saltos de precio como haga falta, sin volver a preguntar nada.

Un salto es un diccionario de token a puntos básicos (``{WETH: -2000}``: el WETH cae un 20 %), igual
para los dos protocolos. Los resultados van en dólares, **a los precios de después del salto**.

- **Morpho:** cada mercado por separado, del que más debe al que menos. Solo los de fiar.
- **Aave:** un único bloque. Cada cuenta responde con todo lo suyo, y no se puede partir por activo.

A veces el oráculo no se entera de una caída: el del mercado de USDe tiene el precio fijo, y cbBTC
se valora con el precio de BTC. Entonces nadie se puede liquidar, pero la garantía vale menos. Para
eso está ``real``: lo que pasa de verdad, mientras ``cambios`` es lo que ve el oráculo.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property

from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import bloques, fotografiar, morpho_posiciones
from vigia.indexer.fotografiar import CuentasAave, DatosAave, DatosMorpho, PosicionesMorpho
from vigia.precios import ClienteDefiLlama
from vigia.risk import estres, fotos
from vigia.risk.fotos import USD_AAVE
from vigia.risk.salud import PUNTOS_BASICOS, SaldoAave
from vigia.rpc import LlamarLote

type Cambios = Mapping[bytes, int]
"""Token → salto de su precio, en puntos básicos. Los que no están no cambian."""


@dataclass(frozen=True)
class Resultado:
    """En dólares, a los precios de después del salto."""

    deuda: float
    en_riesgo: float
    incobrable: float

    def si_de_verdad(self, real: "Resultado") -> "Resultado":
        """Este es el que ve el oráculo; ``real``, el que saldría si viera los precios de verdad.

        El oráculo decide a quién se puede liquidar. La pérdida es la que habría al vender la
        garantía por lo que vale: latente, hasta que alguien tenga que venderla.
        """
        return Resultado(real.deuda, self.en_riesgo, real.incobrable)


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
    oraculo: str  # su contrato

    def estres(self, cambios: Cambios, real: Cambios | None = None) -> Resultado:
        visto = self._a_precios(cambios)
        return visto if real is None else visto.si_de_verdad(self._a_precios(real))

    def uniforme(self, cambio: int) -> Resultado:
        """La garantía cambia frente a lo prestado: el HF se multiplica por lo mismo."""
        return self.estres({self.garantia: cambio})

    def a_vender(self, cambio: int) -> float:
        """Dólares de garantía que habría que vender tras una caída uniforme, como mucho.

        Es toda la de las posiciones que se podrían liquidar, aunque a alguna le sobre.
        """
        precio = estres.precio_tras(self.precio, cambio)
        valor = estres.garantia_en_riesgo(self.posiciones, precio, self.lltv)
        return valor * self.usd / 10.0**self.decimales

    def incobrable_vendiendo(self, cambio: int, parte: float) -> float:
        """Lo incobrable tras una caída uniforme si al vender se cobra solo ``parte`` del precio.

        Cobrar más que el oráculo (``parte`` > 1) lo gana quien liquida, no los prestamistas.
        """
        precio = estres.precio_tras(self.precio, cambio)
        venta = int(precio * min(1.0, parte))
        sin_pagar = estres.deuda_incobrable(self.posiciones, precio, self.lltv, venta)
        return sin_pagar * self.usd / 10.0**self.decimales

    @cached_property
    def hoy(self) -> Resultado:
        return self._medir(0, 0)

    def _a_precios(self, cambios: Cambios) -> Resultado:
        de_garantia, de_prestado = cambios.get(self.garantia, 0), cambios.get(self.prestado, 0)
        return self._medir(de_garantia, de_prestado) if de_garantia or de_prestado else self.hoy

    def _medir(self, de_garantia: int, de_prestado: int) -> Resultado:
        precio = estres.precio_relativo(self.precio, de_garantia, de_prestado)
        unidad = self.usd * (1 + de_prestado / PUNTOS_BASICOS) / 10**self.decimales
        return Resultado(
            sum(deuda for _, deuda in self.posiciones) * unidad,
            estres.deuda_en_riesgo(self.posiciones, precio, self.lltv) * unidad,
            estres.deuda_incobrable(self.posiciones, precio, self.lltv) * unidad,
        )

    @property
    def deuda(self) -> float:
        """En dólares, hoy."""
        return self.hoy.deuda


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

    def estres(self, cambios: Cambios, real: Cambios | None = None) -> Resultado:
        visto = self._a_precios(cambios)
        return visto if real is None else visto.si_de_verdad(self._a_precios(real))

    def uniforme(self, cambio: int) -> Resultado:
        """Todas las garantías cambian y las deudas no: el HF se multiplica por lo mismo.

        Un activo que es las dos cosas, como el WETH, se parte en dos saldos con distinto precio.
        """
        return self._sumar(
            self._medir(
                [
                    parte
                    for s in saldos
                    for parte in (
                        replace(s, deuda=0, precio=estres.precio_tras(s.precio, cambio)),
                        replace(s, depositado=0),
                    )
                ]
            )
            for saldos in self._saldos
        )

    @cached_property
    def hoy(self) -> Resultado:
        return self._sumar(self._hoy)

    @cached_property
    def _saldos(self) -> list[list[SaldoAave]]:
        """Los de hoy de cada cuenta: de un escenario a otro solo cambian los precios."""
        d = self.datos
        return [
            fotos.saldos_aave(lista, d.indices, d.precios, d.reglas, self.cuentas.bloque)
            for lista in self.cuentas.cuentas.values()
        ]

    @cached_property
    def _hoy(self) -> list[tuple[int, int, int]]:
        return [self._medir(saldos) for saldos in self._saldos]

    def _a_precios(self, cambios: Cambios) -> Resultado:
        """Solo rehace las cuentas que tienen algo que cambia: son decenas de miles."""
        nuevos = estres.precios_tras(self.datos.precios, cambios)
        cambian = {activo: p for activo, p in nuevos.items() if cambios.get(activo)}
        if not cambian:
            return self.hoy
        return self._sumar(
            self._medir(
                [
                    replace(s, precio=cambian[p.activo]) if p.activo in cambian else s
                    for p, s in zip(lista, saldos, strict=True)
                ]
            )
            if any(p.activo in cambian for p in lista)
            else igual
            for lista, saldos, igual in zip(
                self.cuentas.cuentas.values(), self._saldos, self._hoy, strict=True
            )
        )

    @staticmethod
    def _medir(saldos: Sequence[SaldoAave]) -> tuple[int, int, int]:
        """Lo que debe una cuenta, lo que tiene en riesgo y lo que se perdería."""
        en_riesgo = estres.deuda_en_riesgo_aave([saldos])
        # Si no se puede liquidar no se pierde nada: sin calcular otra vez el HF
        incobrable = estres.incobrable_aave(saldos) if en_riesgo else 0
        return sum(s.valor_deuda for s in saldos), en_riesgo, incobrable

    @staticmethod
    def _sumar(cuentas: Iterable[tuple[int, int, int]]) -> Resultado:
        deuda = en_riesgo = incobrable = 0
        for a, b, c in cuentas:
            deuda, en_riesgo, incobrable = deuda + a, en_riesgo + b, incobrable + c
        return Resultado(deuda / USD_AAVE, en_riesgo / USD_AAVE, incobrable / USD_AAVE)


@dataclass(frozen=True)
class Cartera:
    mercados: Sequence[Mercado]  # de más a menos deuda
    aave: Aave
    bloque_morpho: int
    bloque_aave: int
    ts: int  # hora Unix del más antiguo de los dos bloques
    fuera: Sequence[Fuera]
    desajustes: int  # mercados cuya deuda no coincide con la del contrato: pueden faltar eventos

    @property
    def garantias(self) -> set[bytes]:
        """Los tokens que respaldan alguna deuda de Morpho, y todos los activos de Aave."""
        return {m.garantia for m in self.mercados} | set(self.aave.datos.precios)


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
        oraculo, _ = morpho_posiciones.oraculo_y_lltv(m.params[x][1])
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
            Mercado(
                x,
                nombre,
                garantia,
                prestado,
                posiciones,
                precio,
                d.lltv[x],
                decimales,
                usd,
                oraculo,
            )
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
