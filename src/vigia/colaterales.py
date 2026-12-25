"""Qué garantías respaldan más deuda en cada trimestre, en Morpho Blue y Aave V3.

Para estudiar el pasado no vale la lista de hoy: faltarían las garantías que se usaron mucho y ya
nadie usa (sesgo de supervivencia). Aquí se reconstruye cuánta deuda había detrás de cada una en
muchas fechas («cortes»), solo con lo que se sabía en cada fecha:

- **Morpho.** Cada mercado tiene una sola garantía: toda su deuda es de ella. Un mercado cuenta si
  es de fiar (``vigia.indexer.fiabilidad``) con los precios y el suministro de ese día, no los de
  hoy. Si ese día falta el precio de la garantía, basta con que lo tuviera en otro corte.
- **Aave.** Las garantías de un usuario responden juntas de todo lo que debe, así que su deuda se
  reparte entre ellas según lo que vale cada una.

La puntuación de una garantía en un trimestre es la media de los cortes de ese trimestre. Los
dólares son orientativos (coma flotante): sirven para ordenar, no para decidir liquidaciones.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import LiteralString

import polars as pl
from psycopg import sql

from vigia import bd
from vigia.bd import Conexion
from vigia.config import BASE
from vigia.indexer import aave_posiciones, fiabilidad
from vigia.precios import CONFIANZA_MINIMA, Precio
from vigia.rpc import LlamarLote
from vigia.tokens import Token

DIAS_DE_CORTE = (1, 16)
"""Dos cortes al mes, a las 00:00 UTC."""

DEUDA_MINIMA = 10_000.0
"""Dólares. Un mercado de Morpho con menos deuda no cambia ningún puesto: no se mira más."""

RAY = float(aave_posiciones.RAY)
DOLAR_AAVE = 10.0**8
"""El oráculo de Aave da los dólares con 8 decimales."""

ANTIGUEDAD_PRECIO = 26 * 3600
MOMENTOS_PRECIO = tuple(horas * 3600 for horas in (24, 18, 12, 6, 3, 1, 0))
"""Para ordenar vale el precio de la víspera, y hace falta: DefiLlama guarda el de algunos tokens
solo una o dos veces al día. Con la hora de margen de las fotos, wsuperOETHb (hasta 16 M$ de deuda
en 2025) no tendría precio en ningún corte de ese año y desaparecería de la lista."""

RETRASO_MAXIMO = timedelta(hours=1)
"""Entre el último evento y el corte. Más, es que faltan eventos."""

UN_CENTAVO = 0.01
"""Dólares. Con menos garantía que esto, el reparto solo sería ruido."""

PRESTADO_SIN_PRECIO = "el token prestado no tiene precio fiable"

ESQUEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "corte": pl.Datetime("us", "UTC"),
    "protocolo": pl.String,
    "colateral": pl.String,
    "usd": pl.Float64,
}
ESQUEMA_DESCARTES: dict[str, pl.DataType | type[pl.DataType]] = {
    "corte": pl.Datetime("us", "UTC"),
    "mercado": pl.String,
    "colateral": pl.String,
    "prestado": pl.String,
    "motivo": pl.String,
    "usd": pl.Float64,
}


@dataclass(frozen=True)
class Corte:
    """El final de ``bloque``, el último con eventos antes de ``momento``."""

    momento: datetime
    bloque: int


@dataclass(frozen=True)
class MercadoMorpho:
    """Un mercado en un corte, con lo que se debe y lo que hay de garantía, en unidades mínimas."""

    id: str
    prestado: str
    colateral: str
    deuda: int
    garantia: int


@dataclass(frozen=True)
class Descarte:
    """Un mercado que no cuenta, y por qué. ``usd``: su deuda, o 0 si no se sabe cuánto vale."""

    mercado: MercadoMorpho
    motivo: str
    usd: float


def momentos(desde: date, hasta: datetime) -> list[datetime]:
    """Los días ``DIAS_DE_CORTE`` de cada mes, a las 00:00 UTC, desde ``desde`` hasta ``hasta``."""
    lista = []
    anio, mes = desde.year, desde.month
    while datetime(anio, mes, 1, tzinfo=UTC) <= hasta:
        lista += [datetime(anio, mes, dia, tzinfo=UTC) for dia in DIAS_DE_CORTE]
        anio, mes = (anio, mes + 1) if mes < 12 else (anio + 1, 1)
    return [m for m in lista if desde <= m.date() and m <= hasta]


def leer_cortes(con: Conexion, cuando: Sequence[datetime]) -> list[Corte]:
    """El bloque de cada momento.

    Con los avisos de índices de Aave, que salen cada pocos segundos: buscar la hora en todos los
    eventos tardaría unos 9 segundos por corte.
    """
    filas = con.execute(
        "SELECT width_bucket(ts, %s::timestamptz[]), max(block), max(ts)"
        " FROM aave.reserve_data_updated"
        " WHERE chain_id = %s GROUP BY 1",
        (list(cuando), BASE),
    ).fetchall()
    por_tramo = {int(k): (int(b), ts) for k, b, ts in filas}
    # El tramo k va del momento k - 1 (incluido) al k: su último bloque es el corte del momento k.
    faltan = [
        m
        for k, m in enumerate(cuando)
        if k not in por_tramo or m - por_tramo[k][1] > RETRASO_MAXIMO
    ]
    if faltan:
        raise ValueError(f"No hay eventos justo antes de {faltan[0]:%Y-%m-%d}")
    return [Corte(m, por_tramo[k][0]) for k, m in enumerate(cuando)]


# --------------------------------------------------------------------------------- Morpho Blue

_MORPHO = """
SELECT tramo, '0x' || encode(id, 'hex'), sum(deuda), sum(garantia) FROM (
  SELECT width_bucket(block, %(limites)s::bigint[]) AS tramo, id, borrow_assets AS deuda,
         0 AS garantia
  FROM morpho.debt_changes WHERE chain_id = %(red)s AND block <= %(ultimo)s
  UNION ALL
  SELECT width_bucket(block, %(limites)s::bigint[]), id, 0, collateral
  FROM morpho.position_changes
  WHERE chain_id = %(red)s AND block <= %(ultimo)s AND collateral <> 0) AS m
GROUP BY 1, 2 ORDER BY 1
"""


def _limites(cortes: Sequence[Corte]) -> dict[str, object]:
    """Tramo 0: hasta el primer corte; tramo 1: desde ahí hasta el segundo..."""
    return {
        "red": BASE,
        "limites": [c.bloque + 1 for c in cortes],
        "ultimo": cortes[-1].bloque,
    }


def leer_morpho(
    con: Conexion, cortes: Sequence[Corte]
) -> Iterator[tuple[Corte, list[MercadoMorpho]]]:
    """Los mercados con deuda en cada corte, leyendo los eventos una sola vez.

    Sin los intereses que aún no se habían apuntado, que en un mercado con movimiento son minutos.
    """
    with bd.mismo_instante(con):
        fichas = {
            m: (prestado, colateral)
            for m, prestado, colateral in con.execute(
                "SELECT market_id, loan_token, collateral_token FROM markets"
                " WHERE chain_id = %s AND protocol = 'morpho'",
                (BASE,),
            )
        }
        filas = con.execute(_MORPHO, _limites(cortes)).fetchall()
    por_tramo: dict[int, list[tuple[str, int, int]]] = {}
    for tramo, m, deuda, garantia in filas:
        por_tramo.setdefault(int(tramo), []).append((m, int(deuda), int(garantia)))
    saldos: dict[str, tuple[int, int]] = {}
    for tramo, corte in enumerate(cortes):
        for m, deuda, garantia in por_tramo.get(tramo, []):
            antes = saldos.get(m, (0, 0))
            saldos[m] = antes[0] + deuda, antes[1] + garantia
        yield (
            corte,
            [MercadoMorpho(m, *fichas[m], d, g) for m, (d, g) in saldos.items() if d > 0],
        )


def filtrar_morpho(
    mercados: Sequence[MercadoMorpho],
    precio_de: Callable[[Iterable[str]], Mapping[str, Precio]],
    token_de: Callable[[Iterable[str]], Mapping[str, Token]],
) -> tuple[dict[str, float], list[Descarte]]:
    """(colateral → deuda en dólares de sus mercados de fiar, mercados descartados).

    ``precio_de`` y ``token_de`` responden con lo que se sabía en el corte. Primero se mira solo el
    token prestado: sin su precio no se sabe cuánto se debe, y con él se ve si el mercado importa.
    """
    prestados = {m.prestado for m in mercados}
    fichas = dict(token_de(prestados))
    en_dolares = dict(precio_de(prestados))
    if prestados and not en_dolares:
        raise RuntimeError("No hay precio de ningún token prestado")

    def deuda(m: MercadoMorpho) -> fiabilidad.Parte:
        return fiabilidad.Parte(m.deuda, fichas[m.prestado], en_dolares.get(m.prestado))

    descartes = []
    con_precio = []
    for m in mercados:
        parte = deuda(m)
        if parte.precio is None or parte.precio.confianza < CONFIANZA_MINIMA:
            descartes.append(Descarte(m, PRESTADO_SIN_PRECIO, 0.0))
        elif parte.token.decimales is None:
            descartes.append(Descarte(m, fiabilidad.TOKEN_RARO, 0.0))
        elif parte.usd >= DEUDA_MINIMA:
            con_precio.append(m)

    nuevos = {m.colateral for m in con_precio} - prestados
    fichas |= token_de(nuevos)
    en_dolares |= precio_de(nuevos)
    total: dict[str, float] = {}
    for m in con_precio:
        parte = deuda(m)
        garantia = fiabilidad.Parte(m.garantia, fichas[m.colateral], en_dolares.get(m.colateral))
        estado = fiabilidad.Mercado(m.id, parte, garantia).estado
        if estado == fiabilidad.OK:
            total[m.colateral] = total.get(m.colateral, 0.0) + parte.usd
        else:
            descartes.append(Descarte(m, estado, parte.usd))
    return total, descartes


# ------------------------------------------------------------------------------------- Aave V3

# Solo quien ha pedido prestado alguna vez: los demás no tienen deuda que repartir.
_AAVE_SALDOS = """
COPY (
  SELECT width_bucket(p.block, {limites}::bigint[]) AS tramo, encode(p.reserve, 'hex') AS activo,
         encode(p.address, 'hex') AS usuario, sum(p.scaled_balance)::float8 AS depositado,
         sum(p.scaled_debt)::float8 AS deuda
  FROM aave.position_changes(-1, {ultimo}) AS p
  WHERE p.address IN (SELECT on_behalf_of FROM aave.borrow WHERE block <= {ultimo})
  GROUP BY 1, 2, 3
) TO STDOUT (FORMAT csv, HEADER)
"""

# El último cambio de cada garantía en cada tramo.
_AAVE_GARANTIAS = """
COPY (
  SELECT DISTINCT ON (tramo, reserve, user_address) tramo, encode(reserve, 'hex') AS activo,
         encode(user_address, 'hex') AS usuario, enabled::int AS garantia
  FROM (
    SELECT width_bucket(block, {limites}::bigint[]) AS tramo, block, log_index, reserve,
           user_address, true AS enabled
    FROM aave.reserve_used_as_collateral_enabled WHERE block <= {ultimo}
    UNION ALL
    SELECT width_bucket(block, {limites}::bigint[]), block, log_index, reserve, user_address, false
    FROM aave.reserve_used_as_collateral_disabled WHERE block <= {ultimo}) AS c
  ORDER BY tramo, reserve, user_address, block DESC, log_index DESC
) TO STDOUT (FORMAT csv, HEADER)
"""


def _copiar(
    con: Conexion,
    consulta: LiteralString,
    cortes: Sequence[Corte],
    columnas: dict[str, type[pl.DataType]],
) -> pl.DataFrame:
    """Resultado de una consulta grande. Con COPY no hay que crear un objeto por cada fila."""
    limites = _limites(cortes)
    orden = sql.SQL(consulta).format(
        limites=sql.Literal(limites["limites"]), ultimo=sql.Literal(limites["ultimo"])
    )
    with con.cursor() as cur, cur.copy(orden) as copia:
        contenido = b"".join(bytes(trozo) for trozo in copia)
    return pl.read_csv(
        contenido,
        schema={"tramo": pl.Int32, "activo": pl.String, "usuario": pl.String} | columnas,
    )


def leer_aave(con: Conexion, cortes: Sequence[Corte]) -> Iterator[tuple[Corte, pl.DataFrame]]:
    """Saldos escalados de cada usuario y activo en cada corte, leyendo los eventos una sola vez.

    Columnas: ``activo`` y ``usuario`` (hexadecimal sin 0x), ``depositado``, ``deuda`` y
    ``garantia``. Solo quienes han pedido prestado alguna vez.
    """
    with bd.mismo_instante(con):
        aave_posiciones.comprobar_atokens(con, -1, cortes[-1].bloque)
        cambios = _copiar(
            con, _AAVE_SALDOS, cortes, {"depositado": pl.Float64, "deuda": pl.Float64}
        )
        interruptores = _copiar(con, _AAVE_GARANTIAS, cortes, {"garantia": pl.Int8}).with_columns(
            pl.col("garantia").cast(pl.Boolean)
        )
    clave = ["activo", "usuario"]
    saldos = cambios.drop("tramo").clear()
    garantias = interruptores.drop("tramo").clear()
    for tramo, corte in enumerate(cortes):
        nuevos = cambios.filter(pl.col("tramo") == tramo).drop("tramo")
        saldos = (
            pl.concat([saldos, nuevos]).group_by(clave).agg(pl.sum("depositado"), pl.sum("deuda"))
        )
        movidos = interruptores.filter(pl.col("tramo") == tramo).drop("tramo")
        garantias = pl.concat([garantias, movidos]).unique(clave, keep="last", maintain_order=True)
        yield (
            corte,
            saldos.join(garantias, on=clave, how="left").with_columns(
                pl.col("garantia").fill_null(False)
            ),
        )


def repartir(posiciones: pl.DataFrame, valores: pl.DataFrame) -> dict[str, float]:
    """Garantía → deuda en dólares que respalda, repartiendo la de cada usuario entre las suyas.

    ``valores``: por ``activo``, los dólares de una unidad escalada depositada (``por_deposito``) y
    debida (``por_deuda``). Si Ana debe 100 $ y tiene de garantía 300 $ en WETH y 100 $ en cbBTC, a
    WETH le tocan 75 $ y a cbBTC 25 $. La deuda de quien ya no tiene garantía sale con clave ``""``.
    """
    faltan = posiciones.join(valores, on="activo", how="anti")["activo"].unique()
    if faltan.len():
        raise ValueError(f"No se sabe cuánto vale {', '.join(map(str, faltan))}")
    en_dolares = posiciones.join(valores, on="activo").select(
        "activo",
        "usuario",
        garantia=pl.when("garantia").then(pl.col("depositado") * pl.col("por_deposito")),
        deuda=pl.col("deuda") * pl.col("por_deuda"),
    )
    # Al sumar y restar decimales quedan restos minúsculos, también negativos
    en_dolares = en_dolares.with_columns(pl.col("garantia", "deuda").fill_null(0).clip(0))
    total = en_dolares.group_by("usuario").agg(
        pl.sum("deuda").alias("debe"), pl.sum("garantia").alias("tiene")
    )
    con_garantia = total.filter(pl.col("tiene") >= UN_CENTAVO)
    partes = (
        en_dolares.join(con_garantia, on="usuario")
        .group_by("activo")
        .agg((pl.col("debe") * pl.col("garantia") / pl.col("tiene")).sum().alias("usd"))
        .filter(pl.col("usd") > 0)
    )
    reparto = {"0x" + a: float(usd) for a, usd in partes.iter_rows()}
    sin_garantia = float(total["debe"].sum()) - float(con_garantia["debe"].sum())
    return reparto | {"": sin_garantia}


def valores_aave(
    llamar: LlamarLote, activos: Sequence[str], decimales: Mapping[str, int], bloque: int
) -> pl.DataFrame:
    """Lo que vale en dólares cada unidad escalada, según el contrato y su oráculo en ``bloque``."""
    claves = [bytes.fromhex(a) for a in activos]
    indices = aave_posiciones.leer_indices(llamar, claves, bloque)
    precio = aave_posiciones.leer_precios(llamar, claves, bloque)
    unidad = [precio[c] / DOLAR_AAVE / 10.0 ** decimales["0x" + c.hex()] / RAY for c in claves]
    return pl.DataFrame(
        {
            "activo": activos,
            "por_deposito": [indices[c][0] * u for c, u in zip(claves, unidad, strict=True)],
            "por_deuda": [indices[c][1] * u for c, u in zip(claves, unidad, strict=True)],
        }
    )


# ---------------------------------------------------------------------------------- Clasificación


def rescatar(deudas: pl.DataFrame, descartes: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Suma los descartes «sin precio fiable» de colaterales que en otro corte sí lo tuvieron.

    A un token de verdad le puede faltar el precio unas semanas: a PT-LBTC-29MAY2025, sus tres
    primeros meses, con casi 20 M$ de deuda. Lo que se debe sí se sabe, porque sale del precio del
    token prestado. Usar un corte posterior no es hacer trampa: aquí solo se elige de qué tokens
    hacen falta precios, y sobrar uno no estropea nada. Devuelve las deudas y los descartes que
    quedan.
    """
    es_real = (pl.col("motivo") == fiabilidad.SIN_PRECIO) & pl.col("colateral").is_in(
        deudas["colateral"].unique().to_list()
    )
    rescatados = (
        descartes.filter(es_real)
        .group_by("corte", "colateral")
        .agg(pl.sum("usd"))
        .with_columns(pl.lit("morpho").alias("protocolo"))
        .select(deudas.columns)
    )
    juntas = pl.concat([deudas, rescatados])
    return (
        juntas.group_by("corte", "protocolo", "colateral").agg(pl.sum("usd")),
        descartes.filter(~es_real),
    )


def clasificar(deudas: pl.DataFrame, cuantos: int = 10) -> pl.DataFrame:
    """Los ``cuantos`` colaterales con más deuda media en cada trimestre.

    ``deudas`` tiene una fila por corte, protocolo y colateral (``ESQUEMA``). Un colateral que no
    sale en un corte debía 0 en él: se divide siempre entre todos los cortes del trimestre.
    """
    trimestre = (
        pl.col("corte").dt.year().cast(pl.String)
        + "T"
        + pl.col("corte").dt.quarter().cast(pl.String)
    )
    con_trimestre = deudas.with_columns(trimestre.alias("trimestre"))
    cortes = con_trimestre.group_by("trimestre").agg(pl.col("corte").n_unique().alias("cortes"))
    por_corte = con_trimestre.group_by("trimestre", "colateral", "corte").agg(
        pl.sum("usd"),
        pl.col("usd").filter(pl.col("protocolo") == "aave").sum().alias("aave"),
    )
    return (
        por_corte.group_by("trimestre", "colateral")
        .agg(pl.sum("usd", "aave"), pl.max("usd").alias("maximo"))
        .join(cortes, on="trimestre")
        .with_columns(pl.col("usd", "aave") / pl.col("cortes"))
        .with_columns(
            pl.col("usd").rank("ordinal", descending=True).over("trimestre").alias("puesto"),
            (pl.col("usd") / pl.sum("usd").over("trimestre")).alias("parte"),
        )
        .filter(pl.col("puesto") <= cuantos)
        .select("trimestre", "puesto", "colateral", "usd", "aave", "maximo", "parte", "cortes")
        .sort("trimestre", "puesto")
    )


def resumir_descartes(descartes: pl.DataFrame) -> pl.DataFrame:
    """Una fila por colateral descartado: de un token inventado puede haber cientos de mercados.

    ``descartes`` tiene una fila por corte y mercado (``ESQUEMA_DESCARTES``). ``maximo`` es la deuda
    de todos sus mercados descartados en su peor corte.
    """
    por_corte = descartes.group_by("colateral", "corte").agg(pl.sum("usd"))
    maximo = por_corte.group_by("colateral").agg(
        pl.max("usd").alias("maximo"), pl.len().alias("cortes")
    )
    motivos = descartes.group_by("colateral").agg(
        pl.col("mercado").n_unique().alias("mercados"),
        pl.col("motivo").unique().sort().str.join(", ").alias("motivos"),
    )
    return maximo.join(motivos, on="colateral").sort("maximo", "colateral", descending=True)
