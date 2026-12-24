"""Reglas de riesgo de Aave V3: configuración de cada activo (reserva) y de cada modo e-Mode.

A diferencia de Morpho, la gobernanza de Aave puede cambiar estas reglas, así que se leen del Pool y
se guardan con el bloque en que se leyeron (ADR-001). Solo se añade una fila cuando algo cambia; si
un activo o un e-Mode desaparece, la fila nueva va marcada como retirada.

El Pool guarda la configuración de un activo en un único número de 256 bits, el «mapa de bits»: cada
grupo de bits es un dato. Los porcentajes van en puntos básicos (8300 = 83 %) y el bonus de
liquidación incluye el 100 % (10500 = 5 % de premio para el liquidador).

Los campos se llaman igual que en el contrato y en las columnas de las tablas ``aave.*``.
"""

from collections.abc import Sequence
from dataclasses import astuple, dataclass, fields
from datetime import UTC, datetime
from itertools import batched
from typing import Any

from vigia import multicall
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import aave, abi
from vigia.indexer.eventos import a_direccion, palabras
from vigia.rpc import LlamarLote
from vigia.tokens import decodificar_texto, leer_tokens

# Posición de cada dato en el mapa de bits: (primer bit, número de bits).
# Fuente: DataTypes.ReserveConfigurationMap del código verificado del Pool de Base (v3.8).
CAMPOS = {
    "ltv": (0, 16),
    "liquidation_threshold": (16, 16),
    "liquidation_bonus": (32, 16),
    "decimals": (48, 8),
    "active": (56, 1),
    "frozen": (57, 1),
    "borrowing_enabled": (58, 1),
    "paused": (60, 1),
    "flashloan_enabled": (63, 1),
    "reserve_factor": (64, 16),
    "borrow_cap": (80, 36),
    "supply_cap": (116, 36),
    "liquidation_protocol_fee": (152, 16),
}


@dataclass(frozen=True)
class Reserva:
    asset: str
    reserve_id: int
    symbol: str
    a_token: str
    debt_token: str
    decimals: int
    ltv: int
    liquidation_threshold: int
    liquidation_bonus: int
    liquidation_protocol_fee: int
    reserve_factor: int
    borrow_cap: int
    supply_cap: int
    active: bool
    frozen: bool
    paused: bool
    borrowing_enabled: bool
    flashloan_enabled: bool


@dataclass(frozen=True)
class EMode:
    """Modo de eficiencia: reglas mejores si el colateral y la deuda son del mismo grupo."""

    category: int
    label: str
    ltv: int
    liquidation_threshold: int
    liquidation_bonus: int
    isolated: bool
    collateral: tuple[str, ...]
    borrowable: tuple[str, ...]
    ltvzero: tuple[str, ...]


def decodificar_mapa(mapa: int) -> dict[str, int | bool]:
    """Mapa de bits de configuración → diccionario con cada dato."""
    datos: dict[str, int | bool] = {}
    for nombre, (inicio, ancho) in CAMPOS.items():
        valor = (mapa >> inicio) & ((1 << ancho) - 1)
        datos[nombre] = bool(valor) if ancho == 1 else valor
    return datos


def activos_del_mapa(mapa: int, por_id: dict[int, str]) -> tuple[str, ...]:
    """Mapa de bits de un e-Mode → activos que incluye: el bit número i es el activo de id i."""
    return tuple(activo for i, activo in por_id.items() if mapa >> i & 1)


def _argumento(valor: int | str) -> str:
    texto = f"{valor:x}" if isinstance(valor, int) else valor.removeprefix("0x")
    return texto.rjust(64, "0")


def _llamada(firma: str, *argumentos: int | str) -> str:
    return abi.selector(firma) + "".join(map(_argumento, argumentos))


def leer_ids(llamar: LlamarLote, bloque: int) -> dict[int, str]:
    """Identificador numérico → activo. Salta los que se hayan retirado (dirección cero)."""
    [total] = aave.leer_pool(llamar, [_llamada("getReservesCount()")], bloque)
    llamadas = [_llamada("getReserveAddressById(uint16)", i) for i in range(int(total, 16))]
    direcciones = map(a_direccion, aave.leer_pool(llamar, llamadas, bloque))
    return {i: d for i, d in enumerate(direcciones) if int(d, 16)}


def leer_reservas(llamar: LlamarLote, bloque: int) -> list[Reserva]:
    por_id = leer_ids(llamar, bloque)

    def de_cada_activo(firma: str) -> list[str]:
        return aave.leer_pool(llamar, [_llamada(firma, a) for a in por_id.values()], bloque)

    mapas = de_cada_activo("getConfiguration(address)")
    atokens = de_cada_activo("getReserveAToken(address)")
    deudas = de_cada_activo("getReserveVariableDebtToken(address)")
    tokens = {t.direccion: t for t in leer_tokens(llamar, por_id.values(), bloque)}
    resultado = []
    for (i, activo), mapa, atoken, deuda in zip(
        por_id.items(), mapas, atokens, deudas, strict=True
    ):
        datos: dict[str, Any] = decodificar_mapa(int(mapa, 16))
        token = tokens[activo]
        if token.decimales != datos["decimals"]:
            raise RuntimeError(f"Decimales distintos en Aave y en el token {activo}")
        resultado.append(
            Reserva(
                asset=activo,
                reserve_id=i,
                symbol=token.simbolo or activo,
                a_token=a_direccion(atoken),
                debt_token=a_direccion(deuda),
                **datos,
            )
        )
    return resultado


def _entero(respuesta: str | None) -> int:
    """Respuesta de un contrato como número; 0 si no respondió."""
    return int(respuesta, 16) if respuesta and respuesta != "0x" else 0


def leer_emodes(llamar: LlamarLote, bloque: int) -> list[EMode]:
    por_id = leer_ids(llamar, bloque)
    configs = aave.leer_pool(
        llamar,
        [_llamada("getEModeCategoryCollateralConfig(uint8)", c) for c in range(1, 256)],
        bloque,
    )
    reglas = {c: tuple(int(p, 16) for p in palabras(config)) for c, config in enumerate(configs, 1)}
    existen = [c for c, (_, umbral, _) in reglas.items() if umbral]  # las demás no existen

    def llamadas(*funciones: str) -> list[str]:
        return [_llamada(f"{funcion}(uint8)", c) for c in existen for funcion in funciones]

    # Las de todas las categorías, juntas: pidiendo una a una, con un nodo lento la ingesta no
    # acabaría de leerlas antes de su plazo.
    textos = aave.leer_pool(
        llamar,
        llamadas(
            "getEModeCategoryLabel",
            "getEModeCategoryCollateralBitmap",
            "getEModeCategoryBorrowableBitmap",
        ),
        bloque,
    )
    # Llegaron después (no están en la v3.5): sin ellas, ni aislada ni activos con LTV cero.
    nuevas = llamadas("getIsEModeCategoryIsolated", "getEModeCategoryLtvzeroBitmap")
    extras = multicall.leer(llamar, [(aave.POOL, datos) for datos in nuevas], bloque)
    resultado = []
    for categoria, (etiqueta, *mapas), (aislado, mapa_ltv_cero) in zip(
        existen, batched(textos, 3), batched(extras, 2), strict=True
    ):
        ltv, umbral, bonus = reglas[categoria]
        colateral, prestable, ltv_cero = (
            activos_del_mapa(_entero(m), por_id) for m in (*mapas, mapa_ltv_cero)
        )
        resultado.append(
            EMode(
                category=categoria,
                label=decodificar_texto(etiqueta) or "",
                ltv=ltv,
                liquidation_threshold=umbral,
                liquidation_bonus=bonus,
                isolated=bool(_entero(aislado)),
                collateral=colateral,
                borrowable=prestable,
                ltvzero=ltv_cero,
            )
        )
    return resultado


def contrastar(llamar: LlamarLote, reservas: Sequence[Reserva], bloque: int) -> list[str]:
    """Diferencias con el PoolDataProvider de Aave, que da los mismos datos ya decodificados."""
    [respuesta] = aave.leer_pool(llamar, [_llamada("ADDRESSES_PROVIDER()")], bloque)
    proveedor = a_direccion(respuesta)
    [respuesta] = multicall.leer_todas(
        llamar, [(proveedor, _llamada("getPoolDataProvider()"))], bloque
    )
    datos = a_direccion(respuesta)
    respuestas = multicall.leer_todas(
        llamar,
        [(datos, _llamada("getReserveConfigurationData(address)", r.asset)) for r in reservas],
        bloque,
        palabras_min=10,
    )
    errores = []
    for r, respuesta in zip(reservas, respuestas, strict=True):
        p = [int(v, 16) for v in palabras(respuesta)]
        # decim., LTV, umbral, bonus, reserve factor, colateral, prestable, -, activo, congelado
        suyo = [*p[:5], bool(p[6]), bool(p[8]), bool(p[9])]
        nuestro = [r.decimals, r.ltv, r.liquidation_threshold, r.liquidation_bonus]
        nuestro += [r.reserve_factor, r.borrowing_enabled, r.active, r.frozen]
        if suyo != nuestro:
            errores.append(f"{r.symbol}: Vigía {nuestro}, Aave {suyo}")
    return errores


def guardar(con: Conexion, filas: Sequence[Reserva] | Sequence[EMode], bloque: int, ts: int) -> int:
    """Añade las filas que sean nuevas o hayan cambiado. Devuelve cuántas añade.

    ``filas`` son todas las que hay en Aave: las que estén guardadas y falten ahí, se han retirado.
    """
    if not filas:
        raise ValueError("Aave no puede quedarse sin activos ni sin e-Mode: la lectura ha fallado")
    tabla = "aave.reserves" if isinstance(filas[0], Reserva) else "aave.emodes"
    columnas = [f.name for f in fields(filas[0])]
    clave, lista = columnas[0], ", ".join(columnas)
    ultimas = con.execute(
        f"SELECT DISTINCT ON ({clave}) {lista}, retired FROM {tabla} WHERE chain_id = {BASE}"
        f" ORDER BY {clave}, block DESC".encode()
    )
    vigentes = {fila[0]: list(fila[:-1]) for fila in ultimas if not fila[-1]}
    # Las tuplas se pasan a listas: PostgreSQL las guarda como arrays.
    valores = [[list(v) if isinstance(v, tuple) else v for v in astuple(f)] for f in filas]
    nuevas = [[*v, False] for v in valores if vigentes.get(v[0]) != v]
    quedan = {v[0] for v in valores}
    retiradas = [[*v, True] for c, v in vigentes.items() if c not in quedan]
    marcas = ", ".join(["%s"] * (len(columnas) + 3))
    momento = datetime.fromtimestamp(ts, UTC)
    with con.transaction(), con.cursor() as cur:
        cur.executemany(
            f"INSERT INTO {tabla} (block, ts, {lista}, retired) VALUES ({marcas})".encode(),
            [[bloque, momento, *v] for v in (*nuevas, *retiradas)],
        )
    return len(nuevas) + len(retiradas)
