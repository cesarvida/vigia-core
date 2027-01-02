"""Prueba de estrés de la cartera real: los mercados de Morpho con más deuda, y Aave.

De momento, con una caída uniforme de la garantía de cada mercado. Los escenarios con una caída por
activo, la liquidez y el informe llegan en los pasos siguientes de T11.

Uso (desde la raíz de vigia-core). Solo lee; necesita la base de datos con la ingesta al día:
    uv run --env-file .env python scripts/estres.py [cuántos mercados, 20 por defecto]
"""

import sys
import time
from datetime import UTC, datetime

from vigia import bd, cartera, config, fuentes
from vigia.indexer.fotografiar import RETRASO_MAXIMO_FOTO

CAIDAS = (1_000, 2_000, 3_000)
"""En puntos básicos."""


def ensenar(c: cartera.Cartera, cuantos: int, ahora: float) -> None:
    print(f"Datos de {datetime.fromtimestamp(c.ts, UTC):%Y-%m-%d %H:%M} UTC")
    if ahora - c.ts > RETRASO_MAXIMO_FOTO:
        print(f"  OJO: son de hace {(ahora - c.ts) / 3600:.1f} h. ¿Está parada la ingesta?")
    ensenar_morpho(c, cuantos)
    hoy = c.aave.estres({})
    print(
        f"\nAave, bloque {c.bloque_aave:,}: {hoy.deuda / 1e6:,.1f} M$ en"
        f" {len(c.aave.cuentas.cuentas):,} cuentas; en riesgo hoy, {hoy.en_riesgo:,.0f} $"
    )


def ensenar_morpho(c: cartera.Cartera, cuantos: int) -> None:
    total = sum(m.deuda for m in c.mercados)
    print(
        f"\nMorpho, bloque {c.bloque_morpho:,}: {total / 1e6:,.1f} M$ en {len(c.mercados)}"
        " mercados de fiar"
    )
    if c.fuera:
        print("  Fuera de ese total:")
    for f in c.fuera:
        unidades = "deuda desconocida" if f.deuda is None else f"{f.deuda:,.2f} de lo prestado"
        dolares = "" if f.usd is None else f" ({f.usd:,.2f} $)"
        print(f"    {f.nombre[:40]}: {f.motivo}; {f.posiciones:,} con deuda; {unidades}{dolares}")
    if c.desajustes:
        print(f"  OJO: {c.desajustes} mercados no cuadran con el contrato: pueden faltar eventos")
    if not total:
        return

    primeros = c.mercados[:cuantos]
    parte = sum(m.deuda for m in primeros) / total
    print(
        f"\nLos {len(primeros)} primeros, el {parte:.1%} de ese total. En M$: en riesgo/incobrable"
    )
    print("Cada columna: lo que cae la garantía de ese mercado frente a lo que presta")
    titulos = "".join(f"{f'-{x // 100} %' if x else 'hoy':>18}" for x in (0, *CAIDAS))
    print(f"{'':<30}{'LLTV':>6}{'deuda':>9}{titulos}")
    for m in primeros:
        celdas = (m.estres({m.garantia: -x}) for x in (0, *CAIDAS))
        texto = "".join(f"{r.en_riesgo / 1e6:>10,.2f}/{r.incobrable / 1e6:>7,.3f}" for r in celdas)
        print(f"{m.nombre[:29]:<30}{m.lltv / 1e18:>6.1%}{m.deuda / 1e6:>9,.1f}{texto}")


def main() -> None:
    cuantos = int(sys.argv[1]) if sys.argv[1:] else 20
    inicio = time.monotonic()
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        c = cartera.leer(con, fuentes.nodo())
    leida = time.monotonic() - inicio
    ensenar(c, cuantos, time.time())
    print(f"\nLeer, {leida:.1f} s; calcular, {time.monotonic() - inicio - leida:.1f} s")


if __name__ == "__main__":
    main()
