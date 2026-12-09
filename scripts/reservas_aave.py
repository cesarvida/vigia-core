"""Lee las reglas de riesgo de Aave V3 en Base (activos y e-Mode) y las guarda si han cambiado.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/reservas_aave.py

Contrasta cada activo con el contrato PoolDataProvider de Aave, que devuelve los mismos datos ya
decodificados: si algo no coincide, termina con error y no guarda nada.
Sin DATABASE_URL solo muestra las tablas.
"""

import os
import sys

from vigia import bd, fuentes
from vigia.indexer import aave_reservas as R
from vigia.indexer import bloques


def main() -> None:
    llamar = fuentes.nodo()
    bloque, ts = bloques.ultimo_definitivo(llamar)
    reservas = R.leer_reservas(llamar, bloque)
    emodes = R.leer_emodes(llamar, bloque)
    nombre = {x.asset: x.symbol for x in reservas}

    print(f"Aave V3 en Base, bloque {bloque:,}\n")
    print(f"{'Activo':<10} {'Dec':>3} {'LTV':>7} {'Umbral':>7} {'Penaliz.':>8}  Estado")
    for x in reservas:
        penalizacion = max(x.liquidation_bonus - 10_000, 0) / 100
        estado = [
            texto
            for texto, si in (
                ("inactivo", not x.active),
                ("congelado", x.frozen),
                ("pausado", x.paused),
                ("no se presta", not x.borrowing_enabled),
            )
            if si
        ]
        print(
            f"{x.symbol:<10} {x.decimals:>3} {x.ltv / 100:>6.2f}% "
            f"{x.liquidation_threshold / 100:>6.2f}% {penalizacion:>7.2f}%  {', '.join(estado)}"
        )
    print("\ne-Mode:")
    for e in emodes:
        print(
            f"{e.category:>3} {e.label:<32} LTV {e.ltv / 100:.2f}%  umbral "
            f"{e.liquidation_threshold / 100:.2f}%  penaliz. {e.liquidation_bonus / 100 - 100:.2f}%"
            f"{'  aislado' if e.isolated else ''}\n"
            f"      garantía: {', '.join(nombre[a] for a in e.collateral) or '-'}"
            f"  ·  deuda: {', '.join(nombre[a] for a in e.borrowable) or '-'}"
        )

    errores = R.contrastar(llamar, reservas, bloque)
    if errores:
        sys.exit("\nNo coincide con Aave:\n" + "\n".join(errores))
    print(f"\n{len(reservas)} activos contrastados con el PoolDataProvider de Aave: idénticos")

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return
    with bd.conectar(url) as con:
        a = R.guardar(con, reservas, bloque, ts)
        b = R.guardar(con, emodes, bloque, ts)
    print(f"Guardado: {a} activos y {b} e-Mode nuevos o cambiados")


if __name__ == "__main__":
    main()
