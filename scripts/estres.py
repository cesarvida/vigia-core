"""Prueba de estrés de la cartera real: los mercados de Morpho con más deuda, y Aave.

Primero, con una caída uniforme de la garantía de cada mercado. Después, con los cinco escenarios de
``vigia.escenarios``, cada uno al lado de la caída uniforme del mismo tamaño. Por último, cuánto más
se perdería por vender esa garantía en los DEX de Base (``vigia.liquidez``).

Uso (desde la raíz de vigia-core). Solo lee; necesita la base de datos con la ingesta al día:
    uv run --env-file .env python scripts/estres.py [cuántos mercados, 20 por defecto]
"""

import sys
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from vigia import bd, cartera, config, escenarios, fuentes, liquidez
from vigia.cartera import Cartera, Mercado, Resultado
from vigia.escenarios import Escenario
from vigia.indexer.fotografiar import RETRASO_MAXIMO_FOTO
from vigia.liquidez import ESCALA, IMPACTO, Liquidez, Par

CAIDAS = (1_000, 2_000, 3_000)
"""En puntos básicos."""

LIMITE = 54
"""Segundos desde el principio. Después no se pregunta más por la liquidez, para que el informe de
20 mercados no pase del minuto aunque KyberSwap no conteste. Con más mercados, más tiempo."""

SE_NOTA = 100_000
"""Dólares. Un escenario que no añade esto en riesgo ni en pérdidas no tiene fila: se cuenta."""


def ensenar(c: Cartera, cuantos: int, ahora: float) -> None:
    print(f"Datos de {datetime.fromtimestamp(c.ts, UTC):%Y-%m-%d %H:%M} UTC")
    if ahora - c.ts > RETRASO_MAXIMO_FOTO:
        print(f"  OJO: son de hace {(ahora - c.ts) / 3600:.1f} h. ¿Está parada la ingesta?")
    ensenar_morpho(c, cuantos)
    hoy = c.aave.hoy
    print(
        f"\nAave, bloque {c.bloque_aave:,}: {hoy.deuda / 1e6:,.1f} M$ en"
        f" {len(c.aave.cuentas.cuentas):,} cuentas; en riesgo hoy, {hoy.en_riesgo:,.0f} $"
    )
    ensenar_escenarios(c)


def ensenar_morpho(c: Cartera, cuantos: int) -> None:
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
        celdas = (m.uniforme(-x) for x in (0, *CAIDAS))
        texto = "".join(f"{r.en_riesgo / 1e6:>10,.2f}/{r.incobrable / 1e6:>7,.3f}" for r in celdas)
        print(f"{m.nombre[:29]:<30}{m.lltv / 1e18:>6.1%}{m.deuda / 1e6:>9,.1f}{texto}")


def sumar(resultados: Sequence[Resultado]) -> Resultado:
    return Resultado(
        sum(r.deuda for r in resultados),
        sum(r.en_riesgo for r in resultados),
        sum(r.incobrable for r in resultados),
    )


type Caso = tuple[Resultado, Resultado]
"""Lo de Morpho y lo de Aave."""


def de_morpho(c: Cartera, caso: Callable[[Mercado], Resultado]) -> Resultado:
    return sumar([caso(m) for m in c.mercados])


def probar(c: Cartera, e: Escenario) -> Caso:
    morpho = de_morpho(c, lambda m: m.estres(e.cambios, e.real))
    return morpho, c.aave.estres(e.cambios, e.real)


def uniforme(c: Cartera, cambio: int) -> Caso:
    return de_morpho(c, lambda m: m.uniforme(cambio)), c.aave.uniforme(cambio)


def se_nota(caso: Caso, hoy: Caso) -> bool:
    return any(
        r.en_riesgo - h.en_riesgo >= SE_NOTA or r.incobrable - h.incobrable >= SE_NOTA
        for r, h in zip(caso, hoy, strict=True)
    )


def celda(r: Resultado) -> str:
    return f"{r.en_riesgo / 1e6:>8,.1f}/{r.incobrable / 1e6:>7,.3f}"


def fila(nombre: str, casos: Sequence[Caso]) -> None:
    """Las columnas de Morpho y, detrás, las de Aave."""
    print(f"{nombre:<28}" + " |".join("".join(map(celda, p)) for p in zip(*casos, strict=True)))


def ensenar_escenarios(c: Cartera) -> None:
    """Morpho y Aave enteros: una fila por escenario y una columna por tamaño de la caída."""
    garantias = c.garantias
    hoy = de_morpho(c, lambda m: m.hoy), c.aave.hoy
    todas = [escenarios.todas_las_volatiles(garantias, -x) for x in CAIDAS]
    pasado = escenarios.historico(garantias)

    print("\nEscenarios, con todos los mercados. En M$: en riesgo/incobrable")
    titulos = "".join(f"{f'-{x // 100} %':>16}" for x in CAIDAS)
    print(f"{'':<28}{titulos} |{titulos}")
    print(f"{'':<28}{'Morpho':>16}{'':<32} |{'Aave':>16}")
    fila("Caída uniforme", [uniforme(c, -x) for x in CAIDAS])
    print("Hipotéticos: dicen qué pasaría, no con qué frecuencia")
    fila(f"  {todas[0].nombre}", [probar(c, e) for e in todas])
    for titulo, grupo in (
        ("  Cae una familia y el resto no", escenarios.solo_una),
        ("  El oráculo no lo ve", escenarios.sin_que_se_vea),
    ):
        print(titulo)
        sin_fila = 0
        for tamanos in zip(*(grupo(-x) for x in CAIDAS), strict=True):
            casos = [probar(c, e) for e in tamanos]
            if any(se_nota(caso, hoy) for caso in casos):
                fila(f"    {tamanos[0].nombre}", casos)
            else:
                sin_fila += 1
        print(f"    {sin_fila} más, sin añadir {SE_NOTA:,} $ en riesgo ni en pérdidas")
    print("\nHistórico: lo que hizo cada activo, con la cartera de hoy")
    print(f"{'':<28}{'Morpho':>16} |{'Aave':>16}")
    fila(f"  {pasado.nombre}", [probar(c, pasado)])
    raras = escenarios.sin_clasificar(garantias)
    respaldan = sum(m.deuda for m in c.mercados if m.garantia in raras)
    print(
        f"{len(raras)} garantías sin clasificar caen como las volátiles: en Morpho respaldan"
        f" {respaldan:,.0f} $"
    )

    print(f"\nDónde se pierde más en Morpho, con un -{CAIDAS[-1] // 100} % salvo en el histórico")
    ensenar_peores("Caída uniforme", c, {m.id: m.uniforme(-CAIDAS[-1]) for m in c.mercados})
    for nombre, e in ((todas[-1].nombre, todas[-1]), ("Histórico", pasado)):
        ensenar_peores(nombre, c, {m.id: m.estres(e.cambios, e.real) for m in c.mercados})


def ensenar_peores(nombre: str, c: Cartera, casos: Mapping[bytes, Resultado]) -> None:
    peores = sorted(c.mercados, key=lambda m: casos[m.id].incobrable, reverse=True)[:5]
    pierden = ((m.nombre, casos[m.id].incobrable) for m in peores)
    print(f"  {nombre:<20}" + "; ".join(f"{m} {x / 1e6:,.3f}" for m, x in pierden if x))


def ensenar_liquidez(c: Cartera, medida: Mapping[Par, Liquidez | None]) -> None:
    """Una fila por par, con todos sus mercados: venden en los mismos sitios."""
    print(f"""
Liquidez: lo mismo, pero vendiendo la garantía en los DEX de Base (KyberSwap, ahora). En M$
  absorbe: lo más que se vende de una vez perdiendo un {IMPACTO:.0%} o menos (se prueba hasta \
{ESCALA[-1] / 1e6:,.0f} M$)
  vender: la garantía de lo que está en riesgo si cae un 10, un 20 o un 30 %
  tandas: lo incobrable si se vende poco a poco, perdiendo un {IMPACTO:.0%} cada vez
  golpe: lo incobrable si se vende todo a la vez y solo ahí. Es un tope, no una previsión
  —: ni {ESCALA[0]:,} $ se venden perdiendo un {IMPACTO:.0%} o menos""")
    titulos = "".join(f"{f'-{x // 100} %: vender':>15}{'tandas':>9}{'golpe':>8}" for x in CAIDAS)
    print(f"{'':<18}{'absorbe':>8}{titulos}")
    for par, curva in medida.items():
        suyos = [m for m in c.mercados if (m.garantia, m.prestado) == par]
        nombre = f"{suyos[0].nombre[:17]:<18}"
        # Se ha medido con el oráculo del primero, y los demás pueden decir otro precio
        frente = {m.id: suyos[0].precio / m.precio if m.precio else 0.0 for m in suyos}
        if curva is None:
            print(f"{nombre}sin cotización: no se sabe")
            continue
        celdas = ""
        for x in CAIDAS:
            venta = sum(m.a_vender(-x) * frente[m.id] for m in suyos)
            golpe = curva.parte(venta)
            # Si todo cabe en una tanda se vende a su precio; si no, al peor que se acepta
            tandas = max(golpe, 1 - IMPACTO)
            partes = (tandas if curva.profundidad else None, golpe)
            celdas += f"{venta / 1e6:>15,.2f}"
            for parte, ancho in zip(partes, (9, 8), strict=True):
                if parte is None:
                    celdas += f"{'—':>{ancho}}"
                else:
                    falta = sum(m.incobrable_vendiendo(-x, parte * frente[m.id]) for m in suyos)
                    celdas += f"{falta / 1e6:>{ancho},.2f}"
        print(f"{nombre}{curva.profundidad / 1e6:>8,.2f}{celdas}")


def main() -> None:
    cuantos = int(sys.argv[1]) if sys.argv[1:] else 20
    inicio = time.monotonic()
    with bd.conectar(config.variable("DATABASE_URL")) as con:
        c = cartera.leer(con, fuentes.nodo())
    leida = time.monotonic() - inicio
    # Preguntar tarda medio minuto por el límite de KyberSwap: mientras, se calcula lo demás
    with ThreadPoolExecutor(1) as hilo:
        kyber = liquidez.KyberSwap(hasta=inicio + LIMITE * max(1, cuantos / 20))
        medida = hilo.submit(liquidez.medir, c.mercados[:cuantos], fuentes.nodo(), kyber)
        ensenar(c, cuantos, time.time())
        calculada = time.monotonic() - inicio
        ensenar_liquidez(c, medida.result())
    print(
        f"\nLeer, {leida:.1f} s; calcular, {calculada - leida:.1f} s;"
        f" total, {time.monotonic() - inicio:.1f} s"
    )


if __name__ == "__main__":
    main()
