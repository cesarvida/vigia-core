"""Cuenta las posiciones con deuda de Morpho Blue y Aave V3: por tamaño y por factor de salud.

Uso (desde la raíz de vigia-core):
    uv run --env-file .env python scripts/contar_posiciones.py

En el último bloque del que están todos los eventos de los dos protocolos. Sirve para dimensionar
las fotos del HF (sección 7.4 del plan): cada hora las de 100 $ o más y cada 5 minutos las que
están en riesgo.

- Morpho: posiciones (usuario y mercado) en mercados de fiar; la deuda, con los intereses al día
  y en dólares con el precio de DefiLlama del token prestado.
- Aave: cuentas (usuario), porque el HF es de toda la cuenta; en dólares con el oráculo de Aave.

Los dólares son orientativos (coma flotante); el HF, exacto (``vigia.risk.salud``).
"""

import sys
from collections import defaultdict
from collections.abc import Sequence

from vigia import bd, config, fuentes, precios, progreso
from vigia.indexer import aave_posiciones as AP
from vigia.indexer import bloques, fiabilidad
from vigia.indexer import morpho_posiciones as MP
from vigia.risk import salud

TRAMOS = (100, 1_000, 10_000, 100_000)
"""Deuda mínima, en dólares."""

RIESGO = (1.0, 1.1, 1.25)
"""Umbrales de HF; 1,25 es el de las fotos cada 5 minutos."""


def informe(nombre: str, deudas: Sequence[tuple[float, int]]) -> None:
    """Imprime los tramos. ``deudas``: (deuda en dólares, HF en WAD) de cada posición."""
    total = sum(d for d, _ in deudas)
    print(f"\n{nombre}: {len(deudas):,} con deuda, {total / 1e6:,.1f} M$")
    print(f"  {'deuda de…':<16}{'cuántas':>10}{'parte de la deuda':>20}")
    for minimo in TRAMOS:
        grupo = [d for d, _ in deudas if d >= minimo]
        print(f"  {f'{minimo:,} $ o más':<16}{len(grupo):>10,}{sum(grupo) / total:>20.2%}")
    grandes = [hf for d, hf in deudas if d >= TRAMOS[0]]
    for umbral in RIESGO:
        n = sum(hf < umbral * salud.WAD for hf in grandes)
        print(f"  de {TRAMOS[0]} $ o más con HF < {umbral:<5}{n:>9,}")


def main() -> None:
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        bloque = min(progreso.leer(con, progreso.eventos(p)) for p in ("morpho", "aave"))
        if bloque == progreso.SIN_EMPEZAR:
            sys.exit("Faltan los eventos de algún protocolo")
        print(f"Bloque {bloque:,}. Reconstruyendo posiciones...", flush=True)
        morpho = MP.posiciones(con, bloque)
        deudas = MP.deudas(con, bloque)
        params = MP.parametros(con)
        de_fiar: dict[str, str] = dict(
            con.execute(
                "SELECT m.market_id, m.loan_token FROM markets AS m"
                " WHERE m.chain_id = %s AND m.protocol = 'morpho' AND m.status = %s",
                (config.BASE, fiabilidad.OK),
            ).fetchall()
        )
        decimales: dict[str, int] = dict(
            con.execute(
                "SELECT address, decimals FROM tokens WHERE chain_id = %s", (config.BASE,)
            ).fetchall()
        )
        aave = AP.posiciones(con, bloque)
        reglas = AP.reglas(con, bloque)
    if reglas is None:
        sys.exit("No hay reglas de Aave guardadas para ese bloque")
    llamar = fuentes.nodo()

    # ------------------------------------------------------------------------------- Morpho Blue
    mercados = sorted(
        {m for m, d in deudas.items() if d.participaciones and "0x" + m.hex() in de_fiar}
    )
    estados = MP.leer_estados(llamar, mercados, bloque)
    tasas = MP.leer_tasas(llamar, params, estados, bloque)
    ts = bloques.lector_rpc(llamar)([bloque])[bloque]
    al_dia = {
        m: deudas[m].con_interes(
            MP.interes_pendiente(deudas[m].activos, tasas[m], ts - estados[m].actualizado)
        )
        for m in mercados
    }
    oraculos = {m: MP.oraculo_y_lltv(params[m][1]) for m in mercados}
    oraculo = MP.leer_precios(llamar, {m: o for m, (o, _) in oraculos.items()}, bloque)
    rotos = [m for m, x in oraculo.items() if x is None]
    prestados = {m: de_fiar["0x" + m.hex()] for m in mercados}
    en_dolares = precios.precios_actuales(set(prestados.values()))
    filas_morpho: list[tuple[float, int]] = []
    sin_precio: list[float] = []
    for p in morpho:
        if p.participaciones and p.mercado in al_dia:
            token = prestados[p.mercado]
            deuda = al_dia[p.mercado].de(p.participaciones)
            usd = deuda / 10 ** decimales[token] * en_dolares[token].usd
            x = oraculo[p.mercado]
            if x is None:
                sin_precio.append(usd)
                continue
            filas_morpho.append((usd, salud.morpho(p.garantia, deuda, x, oraculos[p.mercado][1])))
    informe("Morpho Blue (posiciones en mercados de fiar)", filas_morpho)
    print(
        f"  y {len(sin_precio):,} más ({sum(sin_precio) / 1e6:,.2f} M$) en {len(rotos)} mercados"
        " con el oráculo roto: sin HF"
    )

    # ------------------------------------------------------------------------------------ Aave V3
    activos = sorted({q.activo for q in aave})
    indices = AP.leer_indices(llamar, activos, bloque)
    precio = AP.leer_precios(llamar, activos, bloque)
    por_usuario: defaultdict[bytes, list[salud.SaldoAave]] = defaultdict(list)
    for q in aave:
        por_usuario[q.direccion].append(
            salud.SaldoAave(
                depositado=AP.a_importe(q.depositado, indices[q.activo][0], bloque, False),
                deuda=AP.a_importe(q.deuda, indices[q.activo][1], bloque, True),
                garantia=q.garantia,
                precio=precio[q.activo],
                decimales=reglas.decimales[q.activo],
                umbral=reglas.umbral(q.activo, q.emode),
            )
        )
    filas_aave = [
        (sum(s.deuda * s.precio / 10 ** (s.decimales + 8) for s in saldos), salud.aave(saldos))
        for saldos in por_usuario.values()
        if any(s.deuda for s in saldos)
    ]
    informe("Aave V3 (cuentas)", filas_aave)


if __name__ == "__main__":
    main()
