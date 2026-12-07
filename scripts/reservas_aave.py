"""Lee las reglas de riesgo de Aave V3 en Base (activos y e-Mode) y las guarda si han cambiado.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/reservas_aave.py

Contrasta cada activo con el contrato PoolDataProvider de Aave, que devuelve los mismos datos ya
decodificados: si algo no coincide, termina con error y no guarda nada.
Sin DATABASE_URL solo muestra las tablas.
"""

import os
import sys

from vigia import rpc
from vigia.indexer import aave, abi, bloques, carga
from vigia.indexer import aave_reservas as R
from vigia.indexer.eventos import a_direccion, palabras


def contrastar(llamar: rpc.LlamarLote, reservas: list[R.Reserva], bloque: int) -> list[str]:
    """Diferencias entre nuestra lectura y la del PoolDataProvider de Aave."""

    def llamada(destino: str, datos: str) -> rpc.Llamada:
        return "eth_call", [{"to": destino, "data": datos}, hex(bloque)]

    [proveedor] = aave.leer_pool(llamar, [abi.selector("ADDRESSES_PROVIDER()")], bloque)
    [r] = llamar([llamada(a_direccion(proveedor), abi.selector("getPoolDataProvider()"))])
    datos = a_direccion(r["result"])
    funcion = abi.selector("getReserveConfigurationData(address)")
    respuestas = llamar([llamada(datos, funcion + x.asset[2:].rjust(64, "0")) for x in reservas])
    errores = []
    for x, r in zip(reservas, respuestas, strict=True):
        p = [int(v, 16) for v in palabras(r["result"])]
        # decim., LTV, umbral, bonus, reserve factor, colateral, prestable, -, activo, congelado
        suyo = [*p[:5], bool(p[6]), bool(p[8]), bool(p[9])]
        nuestro = [x.decimals, x.ltv, x.liquidation_threshold, x.liquidation_bonus]
        nuestro += [x.reserve_factor, x.borrowing_enabled, x.active, x.frozen]
        if suyo != nuestro:
            errores.append(f"{x.symbol}: Vigía {nuestro}, Aave {suyo}")
    return errores


def main() -> None:
    clave = os.environ.get("ALCHEMY_API_KEY", "").strip()
    if not clave:
        sys.exit("Falta ALCHEMY_API_KEY en .env")
    llamar = rpc.cliente_rpc(f"https://base-mainnet.g.alchemy.com/v2/{clave}")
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

    errores = contrastar(llamar, reservas, bloque)
    if errores:
        sys.exit("\nNo coincide con Aave:\n" + "\n".join(errores))
    print(f"\n{len(reservas)} activos contrastados con el PoolDataProvider de Aave: idénticos")

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return
    with carga.conectar(url) as con:
        a = R.guardar(con, reservas, bloque, ts)
        b = R.guardar(con, emodes, bloque, ts)
    print(f"Guardado: {a} activos y {b} e-Mode nuevos o cambiados")


if __name__ == "__main__":
    main()
