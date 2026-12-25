"""Las fotos de un día: si están todas, si sus cifras son posibles y si su deuda suma la real."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from vigia import tramo
from vigia.bd import Conexion
from vigia.calidad.base import Control, Dia
from vigia.config import BASE
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import aave_reservas, fiabilidad
from vigia.indexer import morpho_posiciones as MP
from vigia.indexer.fotografiar import MINIMO_CADA_HORA
from vigia.risk import fotos, salud
from vigia.rpc import LlamarLote

_POR_HORA = """
SELECT date_trunc('hour', s.ts, 'UTC'), p.protocol, count(DISTINCT s.ts), min(s.ts),
  array_agg(DISTINCT s.block),
  count(*) FILTER (WHERE s.debt_usd >= 100 OR s.debt_usd IS NULL),
  count(*) FILTER (WHERE s.debt_usd IS NULL),
  count(*) FILTER (WHERE s.debt_usd < 100)
FROM positions_snapshot AS s JOIN positions AS p ON p.id = s.position_id
WHERE p.chain_id = %s AND s.ts >= %s AND s.ts < %s
GROUP BY 1, 2
"""

# Solo la foto completa del día tiene deudas por debajo del mínimo de las de cada hora
_COMPLETA = """
SELECT s.ts, s.block FROM positions_snapshot AS s JOIN positions AS p ON p.id = s.position_id
WHERE s.ts >= %(desde)s AND s.ts < %(hasta)s AND s.debt_usd < %(minimo_hora)s
  AND p.chain_id = %(red)s AND p.protocol = %(protocolo)s
ORDER BY s.ts LIMIT 1
"""


def por_hora(con: Conexion, desde: datetime, hasta: datetime) -> list[tramo.FotoHora]:
    """Lo que hay guardado de cada hora y protocolo."""
    return [
        tramo.FotoHora(
            hora.astimezone(UTC), protocolo, momentos, primera.astimezone(UTC), frozenset(b), *n
        )
        for hora, protocolo, momentos, primera, b, *n in con.execute(
            _POR_HORA, (BASE, desde, hasta)
        )
    ]


def completa(con: Conexion, d: Dia, protocolo: str) -> tuple[datetime, int] | None:
    """La hora y el bloque de la foto completa de ese día."""
    buscar = {
        "red": BASE,
        "protocolo": protocolo,
        "desde": d.inicio,
        "hasta": d.fin,
        "minimo_hora": MINIMO_CADA_HORA,
    }
    fila = con.execute(_COMPLETA, buscar).fetchone()
    return None if fila is None else (fila[0], fila[1])


def hay_fotos(con: Conexion, d: Dia) -> bool:
    """Si ese día ya se hacían fotos. Sin ninguna en toda la tabla, sí: tendría que haberlas."""
    [(primera,)] = con.execute("SELECT min(ts) FROM positions_snapshot").fetchall()
    return primera is None or primera.astimezone(UTC).date() <= d.fecha


def huecos(con: Conexion, d: Dia) -> Control:
    """Una foto por hora y protocolo, y una completa (``tramo.revisar_fotos``)."""
    horas = [d.inicio + timedelta(hours=h) for h in range(24)]
    hallazgos = tramo.revisar_fotos(por_hora(con, d.inicio, d.fin), horas)
    return Control(
        "Fotos: una por hora, y la completa",
        len(horas) * len(tramo.PROTOCOLOS_CON_FOTO),
        [h.texto for h in hallazgos if h.grave],
        [h.texto for h in hallazgos if not h.grave],
    )


# ------------------------------------------------------------------------------ cifras imposibles

EJEMPLOS = 100
"""Fotos con cifras imposibles que se apuntan como mucho: si falla todo, bastan para verlo."""

# En PostgreSQL, NaN es mayor que Infinity. En Aave no se guardan cantidades. En dólares pueden
# faltar la garantía y la deuda, pero las dos a la vez: salen del mismo precio
_IMPOSIBLES = """
SELECT p.protocol, p.market_id, p.address, s.ts, s.hf, s.collateral, s.debt,
       s.collateral_usd, s.debt_usd
FROM positions_snapshot AS s JOIN positions AS p ON p.id = s.position_id
WHERE p.chain_id = %(red)s AND s.ts >= %(desde)s AND s.ts < %(hasta)s
  AND (s.hf >= 0 AND s.hf < 'Infinity'
    AND coalesce(s.collateral_usd, 0) >= 0 AND coalesce(s.collateral_usd, 0) < 'Infinity'
    AND coalesce(s.debt_usd, 0) >= 0 AND coalesce(s.debt_usd, 0) < 'Infinity'
    AND (s.collateral_usd IS NULL) = (s.debt_usd IS NULL)
    AND (p.protocol <> 'morpho' OR (s.collateral >= 0 AND s.collateral < 'Infinity'
      AND s.debt > 0 AND s.debt < 'Infinity'))) IS NOT TRUE
LIMIT %(ejemplos)s
"""


def imposibles(con: Conexion, d: Dia) -> Control:
    """Cifras vacías, negativas o infinitas en cualquier foto del día."""
    buscar = {"red": BASE, "desde": d.inicio, "hasta": d.fin, "ejemplos": EJEMPLOS}
    [(cuantas,)] = con.execute(
        "SELECT count(*) FROM positions_snapshot WHERE ts >= %(desde)s AND ts < %(hasta)s", buscar
    ).fetchall()
    fallos = [
        f"{protocolo} {mercado}, {quien}, {ts.astimezone(UTC):%H:%M}: HF {hf}, garantía {garantia}"
        f" ({garantia_usd} $), deuda {deuda} ({deuda_usd} $)"
        for protocolo, mercado, quien, ts, hf, garantia, deuda, garantia_usd, deuda_usd in (
            con.execute(_IMPOSIBLES, buscar)
        )
    ]
    return Control("Fotos: ninguna cifra imposible", cuantas, fallos)


# ------------------------------------------------------------------ cifras que se contradicen

MISMO_PRECIO = 1e-5
"""Diferencia relativa admitida entre los precios que salen de dos posiciones: lo medido, 1e-7."""

MISMO_HF = 1e-3
"""Lo mismo, entre el HF y el que sale de los dólares. Lo medido no llega a 1e-5, pero un token con
dos decimales redondea más."""

# Precio de un token = dólares / cantidad. Con menos de 100 $ pesa más lo que se redondea. El desvío
# del HF es relativo si pasa de 1 y absoluto si no: casi sin garantía, el contrato lo deja en 0
_COHERENTES = """
SELECT ts, market_id, count(*), min(de_deuda), max(de_deuda), min(de_garantia), max(de_garantia),
       max(abs(por_hf - por_dolares) / greatest(por_hf, por_dolares, debe))
FROM (
  SELECT s.ts, p.market_id, s.debt_usd::float8 AS debe,
         s.debt_usd::float8 / nullif(s.debt, 0) AS de_deuda,
         s.collateral_usd::float8 / nullif(s.collateral, 0) AS de_garantia,
         s.hf::float8 * s.debt_usd AS por_hf,
         s.collateral_usd * (m.lltv / %(wad)s)::float8 AS por_dolares
  FROM positions_snapshot AS s
  JOIN positions AS p ON p.id = s.position_id
  JOIN markets AS m USING (chain_id, protocol, market_id)
  WHERE p.chain_id = %(red)s AND p.protocol = 'morpho'
    AND s.ts >= %(desde)s AND s.ts < %(hasta)s AND s.debt_usd >= %(minimo_hora)s) AS f
GROUP BY ts, market_id ORDER BY ts, market_id
"""


def coherentes(con: Conexion, d: Dia) -> Control:
    """Las cifras de Morpho de todas las fotos del día no se contradicen.

    En un mercado y a una hora, todas las posiciones valoran cada token al mismo precio, y el HF es
    ``garantía en dólares x lltv / deuda en dólares``. En Aave no se puede: se guardan solo totales.
    """
    buscar = {
        "red": BASE,
        "desde": d.inicio,
        "hasta": d.fin,
        "minimo_hora": MINIMO_CADA_HORA,
        "wad": salud.WAD,
    }
    revisadas, fallos = 0, []
    for ts, mercado, cuantas, *precios, desvio in con.execute(_COHERENTES, buscar):
        revisadas += cuantas
        deuda_min, deuda_max, garantia_min, garantia_max = (x or 0.0 for x in precios)
        mal = []
        if deuda_max - deuda_min > deuda_max * MISMO_PRECIO:
            mal.append(f"lo prestado, entre {deuda_min:.6g} y {deuda_max:.6g} $")
        if garantia_max - garantia_min > garantia_max * MISMO_PRECIO:
            mal.append(f"la garantía, entre {garantia_min:.6g} y {garantia_max:.6g} $")
        if (desvio or 0.0) > MISMO_HF:
            mal.append(f"el HF se aparta hasta un {desvio:.2%} del que sale de los dólares")
        if mal:
            fallos.append(f"mercado {mercado}, {ts.astimezone(UTC):%H:%M}: {'; '.join(mal)}")
    return Control("Fotos: las cifras de Morpho no se contradicen", revisadas, fallos)


# ------------------------------------------------------------------------------ la deuda, sumada

DESVIO = 1e-6
"""Diferencia relativa admitida: una millonésima. Lo medido no pasa de una parte en 50 millones."""

UNIDADES = 1_000
"""Unidades mínimas de un token que no cuentan: el contrato redondea la deuda de cada uno. En los
tokens con muchos decimales es aún menos que nada, así que se admite hasta una millonésima."""

_POR_MERCADO = """
SELECT m.market_id, t.decimals, f.deuda, coalesce(m.status_at > %(ts)s, true)
FROM markets AS m JOIN tokens AS t
  ON t.chain_id = m.chain_id AND t.address = m.loan_token AND t.decimals IS NOT NULL
LEFT JOIN (
  SELECT p.market_id, sum(s.debt) AS deuda
  FROM positions_snapshot AS s JOIN positions AS p ON p.id = s.position_id
  WHERE s.ts = %(ts)s AND p.chain_id = %(red)s AND p.protocol = 'morpho'
  GROUP BY p.market_id) AS f ON f.market_id = m.market_id
WHERE m.chain_id = %(red)s AND m.protocol = 'morpho'
  AND (f.deuda IS NOT NULL OR m.status = %(ok)s OR m.status_at > %(ts)s)
"""


def deuda(con: Conexion, llamar: LlamarLote, d: Dia) -> list[Control]:
    """La deuda de todas las posiciones de la foto completa es la que dicen los contratos.

    Si falta alguna posición, o está repetida, o sus cifras están mal, la suma no sale.
    """
    return [_deuda_morpho(con, llamar, d), _deuda_aave(con, llamar, d)]


def _iguales(foto: float, contrato: float, minimo: float) -> bool:
    return abs(foto - contrato) <= contrato * DESVIO + minimo


def _deuda_morpho(con: Conexion, llamar: LlamarLote, d: Dia) -> Control:
    """Mercado a mercado: los de la foto y los que ya eran de fiar entonces, que tienen que salir.

    Uno con el oráculo roto no sale, y es un aviso: no se puede calcular su HF. Si su estado ha
    cambiado después de la foto, no se sabe si tenía que salir, y también es un aviso.
    """
    nombre = "Fotos: la deuda de Morpho suma la del contrato"
    foto = completa(con, d, "morpho")
    if foto is None:
        return Control(nombre, 0, ["No hay foto completa"])
    ts, bloque = foto
    buscar = {"red": BASE, "ts": ts, "ok": fiabilidad.OK}
    filas = {
        bytes.fromhex(m[2:]): (decimales, suma, cambiado)
        for m, decimales, suma, cambiado in con.execute(_POR_MERCADO, buscar)
    }
    params = MP.parametros(con)
    estados = MP.leer_estados(llamar, sorted(filas), bloque)
    tasas = MP.leer_tasas(llamar, params, estados, bloque)
    fallos: list[str] = []
    ausentes: list[bytes] = []
    cambiados: list[bytes] = []
    for m, (decimales, suma, cambiado) in filas.items():
        hasta_la_foto = int(ts.timestamp()) - estados[m].actualizado
        contrato = fotos.deuda_al_dia(estados[m].deuda, tasas[m], hasta_la_foto).activos
        en_la_foto = (suma or 0.0) * 10.0**decimales
        if _iguales(en_la_foto, contrato, max(UNIDADES, 10.0 ** (decimales - 6))):
            continue
        if suma is None:
            (cambiados if cambiado else ausentes).append(m)
        else:
            fallos.append(f"mercado 0x{m.hex()}: {en_la_foto:.10g} en la foto, {contrato} debidos")
    oraculos = {m: MP.oraculo_y_lltv(params[m][1])[0] for m in ausentes}
    precios = MP.leer_precios(llamar, oraculos, bloque)
    sin_foto = {
        "con el oráculo roto": [m for m, precio in precios.items() if precio is None],
        "que han cambiado de estado después": cambiados,
    }
    fallos += [
        f"mercado 0x{m.hex()}: tiene deuda y no sale en la foto"
        for m, precio in precios.items()
        if precio is not None
    ]
    avisos = [
        f"Mercados sin foto, {porque}: {', '.join(f'0x{m.hex()}' for m in cuales)}"
        for porque, cuales in sin_foto.items()
        if cuales
    ]
    return Control(nombre, len(filas), fallos, avisos)


def _deuda_aave(con: Conexion, llamar: LlamarLote, d: Dia) -> Control:
    """En dólares y toda junta: una cuenta mezcla varios activos."""
    nombre = "Fotos: la deuda de Aave suma la del contrato"
    foto = completa(con, d, "aave")
    if foto is None:
        return Control(nombre, 0, ["No hay foto completa"])
    ts, bloque = foto
    # Como float8: una suma en ``real`` pierde miles de dólares
    [(cuentas, suma)] = con.execute(
        "SELECT count(*), sum(s.debt_usd::float8) FROM positions_snapshot AS s"
        " JOIN positions AS p ON p.id = s.position_id"
        " WHERE s.ts = %s AND p.chain_id = %s AND p.protocol = 'aave'",
        (ts, BASE),
    ).fetchall()
    contrato = _debido_en_aave(llamar, bloque)
    fallos = []
    if not _iguales(suma or 0.0, contrato, 1.0):
        fallos.append(f"{suma or 0.0:,.0f} $ en la foto, {contrato:,.0f} $ en el contrato")
    return Control(nombre, cuentas, fallos)


def _debido_en_aave(llamar: LlamarLote, bloque: int) -> float:
    """Los dólares que se deben en total en Aave, con los precios de su oráculo."""
    reservas = {
        bytes.fromhex(r.asset.removeprefix("0x")): r
        for r in aave_reservas.leer_reservas(llamar, bloque)
    }
    tokens: Mapping[bytes, AP.Fichas] = {
        a: AP.Fichas(r.a_token, r.debt_token, r.reserve_id) for a, r in reservas.items()
    }
    totales = AP.leer_totales(llamar, tokens, bloque)
    indices = AP.leer_indices(llamar, list(tokens), bloque)
    precios = AP.leer_precios(llamar, list(tokens), bloque)
    return sum(
        AP.a_importe(totales[a][1], indices[a][1], bloque, True)
        / 10.0 ** reservas[a].decimals
        * precios[a]
        / fotos.USD_AAVE
        for a in tokens
    )
