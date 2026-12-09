"""Compara los recuentos de eventos de Morpho en la base de datos con los de la API de Morpho.

Uso (desde la raíz de vigia-core, con la base de datos en marcha):
    uv run --env-file .env python scripts/comparar_morpho_api.py [AAAA-MM-DD]

Cuenta los eventos anteriores a las 00:00 UTC de esa fecha (por defecto, la del último evento
guardado). Termina con error si algún tipo se desvía más de un 1 %.

La API no publica los AccrueInterest, así que esos no se comparan aquí. Morpho ha anunciado que
retirará su API GraphQL el 31-01-2027: después de esa fecha este script dejará de funcionar.
"""

import os
import sys
from datetime import UTC, datetime

import httpx

from vigia import bd
from vigia.indexer import vistas

API = "https://api.morpho.org/graphql"
BASE = 8453
TOLERANCIA = 0.01
TIPOS = {  # evento del contrato → nombre en la API
    "Supply": "Supply",
    "Withdraw": "Withdraw",
    "Borrow": "Borrow",
    "Repay": "Repay",
    "SupplyCollateral": "SupplyCollateral",
    "WithdrawCollateral": "WithdrawCollateral",
    "Liquidate": "Liquidation",
}


def contar_en_api(corte: int) -> dict[str, int]:
    """Eventos de cada tipo con marca de tiempo anterior a ``corte`` (segundos Unix)."""
    partes = [
        f"{evento}: marketTransactions(first: 1, where: {{chainId_in: [{BASE}], "
        f"type_in: [{tipo}], timestamp_lte: {corte - 1}}}) {{ pageInfo {{ countTotal }} }}"
        for evento, tipo in TIPOS.items()
    ]
    r = httpx.post(API, json={"query": "{" + " ".join(partes) + "}"}, timeout=120)
    datos = r.raise_for_status().json()
    if datos.get("errors"):
        sys.exit(f"La API respondió con error: {datos['errors']}")
    return {e: int(datos["data"][e]["pageInfo"]["countTotal"]) for e in TIPOS}


def contar_en_bd(con: bd.Conexion, corte: int) -> dict[str, int]:
    cuenta = {}
    for evento in TIPOS:
        sql = f"SELECT count(*) FROM morpho.{vistas.nombre_sql(evento)} WHERE ts < to_timestamp(%s)"
        fila = con.execute(sql.encode(), (corte,)).fetchone()
        assert fila is not None
        cuenta[evento] = int(fila[0])
    return cuenta


def main() -> None:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        sys.exit("Falta DATABASE_URL en .env")
    with bd.conectar(url) as con:
        fila = con.execute("SELECT max(ts) FROM events_raw").fetchone()
        if fila is None or fila[0] is None:
            sys.exit("La base de datos no tiene eventos")
        ultimo = fila[0].astimezone(UTC)
        fecha = sys.argv[1] if len(sys.argv) > 1 else f"{ultimo:%Y-%m-%d}"
        dia = datetime.fromisoformat(fecha).replace(tzinfo=UTC)
        if dia > ultimo:
            sys.exit(f"Solo hay datos hasta {ultimo:%Y-%m-%d %H:%M} UTC")
        corte = int(dia.timestamp())
        nuestros = contar_en_bd(con, corte)
    api = contar_en_api(corte)

    print(f"Eventos de Morpho Blue en Base anteriores a {dia:%Y-%m-%d} 00:00 UTC")
    print(f"{'':<20} {'Vigía':>12} {'API':>12} {'diferencia':>11}")
    fuera = []
    for evento in TIPOS:
        a, b = nuestros[evento], api[evento]
        desvio = (a - b) / b if b else float(a != b)
        print(f"{evento:<20} {a:>12,} {b:>12,} {a - b:>+11,}  {desvio:+.4%}")
        if abs(desvio) > TOLERANCIA:
            fuera.append(evento)
    a, b = sum(nuestros.values()), sum(api.values())
    print(f"{'Total':<20} {a:>12,} {b:>12,} {a - b:>+11,}  {(a - b) / b:+.4%}")
    if fuera:
        sys.exit(f"Fuera de ±{TOLERANCIA:.0%}: {', '.join(fuera)}")
    print(f"Todo dentro de ±{TOLERANCIA:.0%}")


if __name__ == "__main__":
    main()
