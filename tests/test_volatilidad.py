"""La volatilidad de un precio, con series de las que se sabe la respuesta."""

import math
import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from ayudas import guion
from hypothesis import given, settings
from hypothesis import strategies as st

from vigia import config, cotizaciones, series
from vigia.bd import Conexion
from vigia.risk import volatilidad as V

T0 = datetime(2025, 3, 1, tzinfo=UTC)
CINCO = timedelta(minutes=5)
HORA = timedelta(hours=1)
EN_UN_DIA = 288
RISKMETRICS = HORA * (math.log(0.5) / math.log(0.94))
"""La vida media de su λ, 0,94 por hora: 11,2 horas."""


def tabla(rendimientos: Sequence[float], pasos: Sequence[int] | None = None) -> pl.DataFrame:
    """Un precio de 100 y los que salen de esos rendimientos, separados por ``pasos`` de 5 min."""
    filas, precio, momento = [(T0, 100.0)], 100.0, T0
    for r, paso in zip(rendimientos, pasos or [1] * len(rendimientos), strict=True):
        precio, momento = precio * math.exp(r), momento + paso * CINCO
        filas.append((momento, precio))
    return pl.DataFrame(filas, schema=series.ESQUEMA, orient="row")


def zigzag(n: int, r: float = 0.002) -> list[float]:
    return [r if i % 2 else -r for i in range(n)]


def test_moverse_siempre_igual_da_la_volatilidad_que_se_calcula_a_mano() -> None:
    """Un 0,2 % cada 5 minutos, 288 veces al día: 0,2 % por la raíz de 288, un 3,39 % diario."""
    esperada = 0.002 * math.sqrt(EN_UN_DIA)
    precios = tabla(zigzag(9 * EN_UN_DIA))
    for medida in (V.ewma(precios), V.realizada(precios), V.realizada(precios, HORA)):
        assert len(medida) > 0 and medida.columns == ["ts", "sigma"]
        assert medida["sigma"].to_list() == pytest.approx([esperada] * len(medida))


def test_por_defecto_un_movimiento_pesa_la_mitad_a_los_dos_dias() -> None:
    quieto = [0.0] * (9 * EN_UN_DIA)
    sigma = dict(V.ewma(tabla([*quieto, 0.1, *quieto])).rows())
    salto = T0 + (len(quieto) + 1) * CINCO
    assert (sigma[salto + 2 * V.DIA] / sigma[salto]) ** 2 == pytest.approx(0.5)
    assert min(sigma) == T0 + 8 * V.DIA  # antes no hay cifra


def test_ewma_es_la_formula_de_riskmetrics() -> None:
    """Con un precio cada hora: varianza = λ · la anterior + (1 - λ) · el último movimiento²."""
    movimientos = [0.01 * math.sin(i * i) for i in range(1, 80)]
    varianza = movimientos[0] ** 2
    esperadas = []
    for r in movimientos[1:]:
        varianza = 0.94 * varianza + 0.06 * r**2
        esperadas.append(math.sqrt(varianza * 24))
    sigma = V.ewma(tabla(movimientos, [12] * len(movimientos)), RISKMETRICS)["sigma"].to_list()
    assert len(sigma) == 79 - 44  # las cuatro vidas medias de calentamiento son 44,8 horas
    assert sigma == pytest.approx(esperadas[-len(sigma) :])


def test_un_hueco_no_dispara_la_volatilidad() -> None:
    """Tras 5 horas sin precio (60 pasos), un salto de raíz de 60 veces lo normal es lo normal."""
    antes, despues = zigzag(9 * EN_UN_DIA), zigzag(EN_UN_DIA)
    rend = [*antes, 0.002 * math.sqrt(60), *despues]
    precios = tabla(rend, [1] * len(antes) + [60] + [1] * len(despues))
    normal = 0.002 * math.sqrt(EN_UN_DIA)
    for medida in (V.ewma(precios), V.realizada(precios), V.realizada(precios, HORA)):
        assert medida["sigma"].to_list() == pytest.approx([normal] * len(medida))


def test_la_realizada_olvida_de_golpe_y_la_ewma_poco_a_poco() -> None:
    quieto = [0.0] * (3 * EN_UN_DIA)
    precios = tabla([*quieto, 0.1, *quieto])
    salto = T0 + (len(quieto) + 1) * CINCO
    dia = dict(V.realizada(precios).rows())
    assert dia[salto - CINCO] == 0
    assert [dia[salto], dia[salto + V.DIA - CINCO]] == pytest.approx([0.1, 0.1])
    assert dia[salto + V.DIA] == pytest.approx(0, abs=1e-7)
    peso = dict(V.ewma(precios, 6 * HORA).rows())
    assert peso[salto - CINCO] == 0
    # La varianza se reduce a la mitad cada 6 horas; la volatilidad es su raíz
    assert peso[salto + 6 * HORA] / peso[salto] == pytest.approx(math.sqrt(0.5))
    assert peso[salto + 12 * HORA] / peso[salto] == pytest.approx(0.5)


def test_un_precio_que_se_queda_quieto_acaba_en_cero() -> None:
    """La suma móvil, de tanto sumar y restar, puede acabar un pelo por debajo de cero.

    Pasa con precios reales tras los cortes de Coinbase, y un negativo no tiene raíz.
    """
    azar = random.Random(64)  # con esta semilla, pasa
    tamanos = [0, 0, 0, 1e-4, 1e-3, 1e-2, 0.1]
    movido = [azar.choice(tamanos) * azar.choice([1, -1]) for _ in range(60)]
    precios = tabla([*movido, *[0.0] * 30])
    suma = V._movimientos(precios)["cuadrado"].rolling_sum_by(precios["ts"][1:], HORA)
    assert (suma < 0).any()
    sigma = V.realizada(precios, HORA)["sigma"].to_list()
    assert sigma[-18:] == pytest.approx([0] * 18, abs=1e-6)


def test_sin_historia_suficiente_no_hay_cifra() -> None:
    corta = tabla(zigzag(EN_UN_DIA - 1))
    assert V.realizada(corta).is_empty() and V.ewma(corta).is_empty()
    justa = tabla(zigzag(EN_UN_DIA))
    assert V.realizada(justa)["ts"].to_list() == [T0 + V.DIA]
    assert V.ewma(justa, 6 * HORA)["ts"].to_list() == [T0 + V.DIA]
    for vacia in (tabla([]), tabla([]).clear()):
        assert V.realizada(vacia).is_empty() and V.ewma(vacia).is_empty()


def ewma_corta(precios: pl.DataFrame) -> pl.DataFrame:
    return V.ewma(precios, HORA / 4)


def realizada_corta(precios: pl.DataFrame) -> pl.DataFrame:
    return V.realizada(precios, HORA)


MEDIDAS = (ewma_corta, realizada_corta)
# Movimientos de hasta un 10 %, con algún hueco
_CAMINOS = st.lists(
    st.tuples(st.floats(-0.1, 0.1), st.sampled_from([1, 1, 1, 2, 70])), min_size=30, max_size=120
)


@settings(deadline=None)
@given(_CAMINOS, st.integers(1, 119))
def test_lo_que_pasa_despues_no_cambia_lo_ya_calculado(
    camino: list[tuple[float, int]], corte: int
) -> None:
    """La prueba de no mirar al futuro: con los precios cortados, salen las mismas cifras."""
    precios = tabla([r for r, _ in camino], [p for _, p in camino])
    hasta_el_corte = precios.head(corte + 1)
    limite = hasta_el_corte["ts"][-1]
    for medir in MEDIDAS:
        con_todo = medir(precios).filter(pl.col("ts") <= limite)
        sin_futuro = medir(hasta_el_corte)
        assert con_todo["ts"].to_list() == sin_futuro["ts"].to_list()
        assert con_todo["sigma"].to_list() == pytest.approx(sin_futuro["sigma"].to_list(), abs=1e-6)


@settings(deadline=None)
@given(_CAMINOS, st.floats(1e-4, 1e5))
def test_da_igual_en_que_moneda_este_y_nunca_sale_una_cifra_rara(
    camino: list[tuple[float, int]], cambio: float
) -> None:
    precios = tabla([r for r, _ in camino], [p for _, p in camino])
    otra = precios.with_columns(pl.col("precio") * cambio)
    for medir in MEDIDAS:
        sigma = medir(precios)["sigma"].to_list()
        assert all(math.isfinite(s) and s >= 0 for s in sigma)
        assert medir(otra)["sigma"].to_list() == pytest.approx(sigma, abs=1e-6)


def test_el_programa_ensena_cada_garantia(
    con_confirmada: Conexion,
    url_bd: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    modulo = guion("volatilidad")
    # Nueve días tranquilos, uno movido y otro intermedio: todas las cifras son distintas
    dias = [*zigzag(9 * EN_UN_DIA, 0.001), *zigzag(EN_UN_DIA, 0.004), *zigzag(EN_UN_DIA)]
    precios = tabla(dias)
    eth = cotizaciones.RECETAS["0x4200000000000000000000000000000000000006"].pasos[0]
    unix = {int(ts.timestamp()): p for ts, p in precios.rows()}
    series.guardar(con_confirmada, eth, unix)

    class Reloj(datetime):
        @classmethod
        def now(cls, tz: object = None) -> "Reloj":
            t = precios["ts"][-1]
            return cls(t.year, t.month, t.day, t.hour, t.minute, tzinfo=UTC)

    monkeypatch.setattr(modulo, "datetime", Reloj)
    monkeypatch.setattr(modulo, "DESDE", T0 - CINCO)
    monkeypatch.setattr(config, "variable", lambda _: url_bd)
    modulo.main()
    salida = capsys.readouterr().out
    [weth] = [x.split() for x in salida.splitlines() if x.startswith("WETH")]
    assert " ".join(weth[1:5]) == "3.79% 3.39% 2025-03-12 00:00"  # ahora
    assert " ".join(weth[5:]) == "3.12% 3.94% 2025-03-11 00:00"  # mediana, y máxima y cuándo
    [xrp] = [x for x in salida.splitlines() if x.startswith("cbXRP")]
    assert "sin precios suficientes" in xrp
    salida.encode("cp1252")
