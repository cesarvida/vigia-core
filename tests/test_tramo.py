"""Qué da por bueno y qué no la comprobación de un tramo de la ingesta."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from vigia import tramo
from vigia.indexer.bloques import LectorMarcas
from vigia.tramo import EventoWindows, FotoHora, Hallazgo

DESDE = datetime(2026, 12, 25, tzinfo=UTC)
HORA = timedelta(hours=1)
MIN = timedelta(minutes=1)
SEGUNDO = timedelta(seconds=1)


def graves(hallazgos: Sequence[Hallazgo]) -> list[str]:
    return [h.texto for h in hallazgos if h.grave]


def para_mirar(hallazgos: Sequence[Hallazgo]) -> list[str]:
    return [h.texto for h in hallazgos if not h.grave]


# ----------------------------------------------------------------------------------------- fotos


def foto(
    hora: int,
    protocolo: str = "morpho",
    con_deuda: int = 1_000,
    minuto: int = 2,
    momentos: int = 1,
    sin_dolares: int = 0,
    menores: int = 0,
) -> FotoHora:
    en_punto = DESDE + hora * HORA
    return FotoHora(
        *(en_punto, protocolo, momentos, en_punto + minuto * MIN, frozenset({100 + hora})),
        *(con_deuda, sin_dolares, menores),
    )


def tres_horas(de_morpho_a_la_una: FotoHora | None = None) -> list[FotoHora]:
    """Las fotos de 3 horas de los dos protocolos, con la completa a las 00."""
    filas = [foto(h, p, menores=50 if h == 0 else 0) for h in range(3) for p in ("morpho", "aave")]
    filas[2] = de_morpho_a_la_una or foto(1)
    return filas


HORAS = [DESDE, DESDE + HORA, DESDE + 2 * HORA]


def test_solo_se_esperan_las_fotos_que_ya_han_tenido_tiempo() -> None:
    ahora = DESDE + 2 * HORA + 39 * MIN
    assert tramo.horas_esperadas(DESDE, 72, ahora) == HORAS[:2]
    assert tramo.horas_esperadas(DESDE, 72, ahora + MIN) == HORAS
    assert len(tramo.horas_esperadas(DESDE, 72, DESDE + 100 * HORA)) == 72


def test_con_una_foto_por_hora_y_la_completa_no_hay_nada_que_decir() -> None:
    assert tramo.revisar_fotos(tres_horas(), HORAS) == []


@pytest.mark.parametrize(
    "cual, falta",
    [(0, "00:00 (morpho)"), (3, "01:00 (aave)"), (5, "02:00 (aave)")],
    ids=["la primera", "la de en medio", "la última"],
)
def test_una_hora_sin_foto_de_un_protocolo_suspende(cual: int, falta: str) -> None:
    filas = tres_horas()
    del filas[cual]
    assert f"Falta la foto de las 25-12 {falta}" in graves(tramo.revisar_fotos(filas, HORAS))


def test_cada_dia_necesita_su_foto_completa() -> None:
    horas = [DESDE + h * HORA for h in range(49)]
    filas = [
        foto(h, p, menores=50 if h in (0, 48) else 0) for h in range(49) for p in ("morpho", "aave")
    ]
    assert graves(tramo.revisar_fotos(filas, horas)) == ["Falta la foto completa del 26-12"]
    ninguna = [f._replace(menores=0) for f in filas]
    assert graves(tramo.revisar_fotos(ninguna, horas)) == [
        f"Falta la foto completa del {dia}-12" for dia in (25, 26, 27)
    ]


def test_un_dia_empezado_a_medias_no_pide_la_completa() -> None:
    filas = [foto(h, p, menores=50 if h == 0 else 0) for h in (-1, 0) for p in ("morpho", "aave")]
    assert tramo.revisar_fotos(filas, [DESDE - HORA, DESDE]) == []


def test_la_completa_puede_ser_la_siguiente_si_fallo_la_de_las_00() -> None:
    filas = [f._replace(menores=50 if f.hora == HORAS[1] else 0) for f in tres_horas()]
    assert tramo.revisar_fotos(filas, HORAS) == []


@pytest.mark.parametrize(
    "rara",
    [
        foto(1, momentos=2),
        foto(1, minuto=11),
        foto(1, con_deuda=1_021),
        foto(1, con_deuda=979),
        foto(1, sin_dolares=51),
    ],
    ids=["dos fotos", "tardía", "sube", "baja", "sin dólares"],
)
def test_una_foto_rara_hay_que_mirarla_pero_no_suspende(rara: FotoHora) -> None:
    hallazgos = tramo.revisar_fotos(tres_horas(rara), HORAS)
    assert hallazgos and not graves(hallazgos)


def test_una_hora_sin_precios_suspende() -> None:
    """Que no los tengan unas pocas posiciones es normal. Que falten en más de un 10 %, no."""
    muchas = tramo.revisar_fotos(tres_horas(foto(1, sin_dolares=101)), HORAS)
    assert graves(muchas) == ["101 sin dólares en la foto de las 25-12 01:00 (morpho)"]
    justas = tramo.revisar_fotos(tres_horas(foto(1, sin_dolares=100)), HORAS)
    assert justas and not graves(justas)


def test_los_cambios_normales_no_molestan() -> None:
    normal = foto(1, minuto=10, con_deuda=1_020, sin_dolares=50)
    assert tramo.revisar_fotos(tres_horas(normal), HORAS) == []
    # Cada protocolo se compara consigo mismo
    filas = [f._replace(con_deuda=5_000) if f.protocolo == "aave" else f for f in tres_horas()]
    assert tramo.revisar_fotos(filas, HORAS) == []


# ------------------------------------------------------------------------------- log de la ingesta


def log(*lineas: tuple[int, str, str]) -> list[tramo.Registro]:
    """Cada línea: (segundos desde ``DESDE``, nivel, mensaje)."""
    texto = "\n".join(
        f"{DESDE + timedelta(seconds=s):%Y-%m-%d %H:%M:%S} {nivel:<7} {mensaje}"
        for s, nivel, mensaje in lineas
    )
    return tramo.leer_log(texto)


def vuelta(segundos: int, definitivo: int = 74_815_869) -> tuple[int, str, str]:
    mensaje = f"Bloque 74,820,802 (definitivo: {definitivo:,}), 858 eventos, 4.0 s"
    return segundos, "INFO", mensaje


def fallida(segundos: int) -> tuple[int, str, str]:
    return segundos, "ERROR", "La vuelta ha fallado"


def test_el_rastro_de_un_error_se_apunta_en_su_linea() -> None:
    texto = (
        "Traceback (most recent call last):\n"  # sin línea delante, no hay dónde apuntarlo
        "2026-12-25 00:00:00 INFO    Bloque 1\n"
        "2026-12-25 00:00:01 WARNING No se ha podido leer: reglas de Aave. 'x'\n"
        "Traceback (most recent call last):\n"
        '  File "directo.py", line 1, in vuelta\n'
        "KeyError: 'x'\n"
        "2026-12-25 00:01:01 INFO    Bloque 1\n"
    )
    registros = tramo.leer_log(texto)
    assert [r.traza for r in registros] == [False, True, False]
    assert registros[1].hora == DESDE + timedelta(seconds=1)


def test_un_log_sin_huecos_no_tiene_nada() -> None:
    registros = log(*(vuelta(s) for s in range(30, 600, 60)))
    assert tramo.revisar_latido(registros, DESDE, DESDE + 10 * MIN) == []
    # Lo que pase después del tramo no cuenta
    registros = log(*(vuelta(s) for s in range(30, 600, 60)), vuelta(7_200))
    assert tramo.revisar_latido(registros, DESDE, DESDE + 10 * MIN) == []


@pytest.mark.parametrize("segundos", [151, 1_801, 3 * 86_400], ids=["corto", "30", "tres días"])
def test_un_hueco_solo_se_mira_porque_se_recupera_al_volver(segundos: int) -> None:
    registros = log(vuelta(0), vuelta(segundos))
    [h] = tramo.revisar_latido(registros, DESDE, DESDE + timedelta(seconds=segundos))
    assert not h.grave


def rato(entra: int, sale: int) -> tuple[datetime, datetime]:
    """Una suspensión, en segundos desde ``DESDE``."""
    return DESDE + timedelta(seconds=entra), DESDE + timedelta(seconds=sale)


@pytest.mark.parametrize(
    "suspension, suspendido",
    [
        (rato(30, 300), True),  # entra al empezar el hueco
        (rato(-3_600, 3_600), True),  # el hueco entero cae dentro
        (rato(300, 300), True),  # sale y vuelve a entrar en el mismo instante
        (rato(-600, 0), False),  # había salido antes del hueco
        (rato(600, 900), False),  # entra después
    ],
    ids=["dentro", "cubre", "momentánea", "antes", "después"],
)
def test_un_hueco_durante_una_suspension_lo_dice(
    suspension: tuple[datetime, datetime], suspendido: bool
) -> None:
    registros = log(vuelta(0), vuelta(600))
    [h] = tramo.revisar_latido(registros, DESDE, DESDE + 10 * MIN, [suspension])
    assert not h.grave
    assert h.texto.endswith("con el portátil en suspensión") is suspendido


def test_cada_hueco_mira_todas_las_suspensiones() -> None:
    registros = log(vuelta(0), vuelta(600), vuelta(660), vuelta(1_260))
    suspensiones = [rato(100, 200), rato(700, 800)]
    hallazgos = tramo.revisar_latido(registros, DESDE, DESDE + 21 * MIN, suspensiones)
    assert [h.texto.endswith("en suspensión") for h in hallazgos] == [True, True]
    # Sin hueco no dice nada: la ingesta ha seguido
    seguidas = log(*(vuelta(s) for s in range(0, 1_320, 60)))
    assert tramo.revisar_latido(seguidas, DESDE, DESDE + 21 * MIN, suspensiones) == []


def test_el_principio_y_el_final_del_tramo_tambien_cuentan() -> None:
    hallazgos = tramo.revisar_latido(log(vuelta(3_600)), DESDE, DESDE + 2 * HORA)
    assert len(para_mirar(hallazgos)) == 2
    assert len(para_mirar(tramo.revisar_latido([], DESDE, DESDE + HORA))) == 1


def test_las_vueltas_fallidas_no_son_latido() -> None:
    registros = log(vuelta(0), *(fallida(s) for s in range(60, 2_400, 60)), vuelta(2_400))
    assert len(para_mirar(tramo.revisar_latido(registros, DESDE, DESDE + 40 * MIN))) == 1


def test_un_definitivo_parado_hay_que_mirarlo_pero_no_suspende() -> None:
    """La cadena puede tardar en dar los bloques por definitivos: la ingesta no tiene la culpa."""
    parado = log(*(vuelta(s) for s in range(0, 2_400, 60)))
    hallazgos = tramo.revisar_definitivo(parado, DESDE, DESDE + 40 * MIN)
    assert not graves(hallazgos)
    assert para_mirar(hallazgos) == ["40 min sin avanzar desde las 25-12 00:00"]
    avanza = log(*(vuelta(s, 74_000_000 + s // 300) for s in range(0, 2_400, 60)))
    assert tramo.revisar_definitivo(avanza, DESDE, DESDE + 40 * MIN) == []
    # Sin vueltas en medio, el rato ya lo cuenta el latido
    sin_vueltas = log(vuelta(0, 1), vuelta(3_600, 2))
    assert tramo.revisar_definitivo(sin_vueltas, DESDE, DESDE + HORA) == []


@pytest.mark.parametrize("minutos, cuantos", [(30, 0), (31, 1)])
def test_el_definitivo_puede_estar_parado_30_min(minutos: int, cuantos: int) -> None:
    registros = log(*(vuelta(s, 1) for s in range(0, minutos * 60, 60)), vuelta(minutos * 60, 2))
    hallazgos = tramo.revisar_definitivo(registros, DESDE, DESDE + minutos * MIN)
    assert len(para_mirar(hallazgos)) == cuantos


def test_los_avisos_normales_de_cada_foto_no_cuentan() -> None:
    registros = log(
        (0, "WARNING", "Sin foto: 56 posiciones con el oráculo roto y 0 de tokens sin decimales"),
        (0, "WARNING", "Sin precio en dólares de fiar de 1 tokens prestados, sus fotos van: 0x33"),
        (1, "INFO", "Aave ha cambiado 2 reglas de riesgo"),
        (2, "DEBUG", "Detalle"),
    )
    assert tramo.revisar_avisos(registros) == []


@pytest.mark.parametrize(
    "aviso",
    [
        "No se ha podido hacer la foto, se reintenta en 5 min. DefiLlama no contesta",
        "No se ha podido leer: reglas de Aave. El nodo no contesta",
        "Sin foto: 56 posiciones con el oráculo roto y 7 de tokens sin decimales",
        "Sin precio en dólares de fiar de 4 tokens prestados, sus fotos van sin dólares: 0x33",
    ],
)
def test_un_aviso_distinto_hay_que_mirarlo(aviso: str) -> None:
    hallazgos = tramo.revisar_avisos(log((0, "WARNING", aviso)))
    assert len(para_mirar(hallazgos)) == 1 and not graves(hallazgos)


def test_los_avisos_iguales_se_cuentan_juntos() -> None:
    aviso = "No se ha podido hacer la foto, se reintenta en {} min. DefiLlama no contesta"
    [h] = tramo.revisar_avisos(
        log((0, "WARNING", aviso.format(5)), (300, "WARNING", aviso.format(10)))
    )
    assert h.texto == "2 x «No se ha podido hacer la foto» (la primera, 25-12 00:00)"


def test_un_error_suspende_y_un_fallo_no_previsto_tambien() -> None:
    assert len(graves(tramo.revisar_avisos(log((0, "CRITICAL", "Algo muy malo"))))) == 1
    no_previsto = tramo.leer_log(
        "2026-12-25 00:00:00 WARNING No se ha podido leer: mercados de fiar. 'x'\n"
        "Traceback (most recent call last):\n"
    )
    assert len(graves(tramo.revisar_avisos(no_previsto))) == 1


def test_varias_vueltas_fallidas_seguidas_suspenden() -> None:
    assert not graves(tramo.revisar_avisos(log(fallida(0), fallida(60))))
    # Con una buena en medio, vuelven a ser sueltas
    sueltas = log(fallida(0), fallida(60), vuelta(120), fallida(180), fallida(240))
    assert not graves(tramo.revisar_avisos(sueltas))
    assert graves(tramo.revisar_avisos(log(fallida(0), fallida(60), fallida(120))))
    # Los avisos que caen entre una y otra no cortan la racha
    aviso = "No se ha podido leer: bloque definitivo. El nodo no contesta"
    con_avisos = log(
        fallida(0),
        (30, "WARNING", aviso),
        fallida(60),
        (90, "INFO", "Poniéndose al día: bloque 1 de 2"),
        fallida(120),
    )
    assert graves(tramo.revisar_avisos(con_avisos))
    # En el log de verdad llevan su rastro debajo, y una suelta sigue sin suspender
    con_rastro = tramo.leer_log(
        "2026-12-25 00:00:00 ERROR   La vuelta ha fallado\nTraceback (most recent call last):\n"
    )
    assert not graves(tramo.revisar_avisos(con_rastro))


SIN_CONECTAR = "Ningún nodo respondió a la llamada: fallo de red (ConnectError)"


def fallidas_por(*causas: str) -> list[tramo.Registro]:
    """Una vuelta fallida por minuto, con su rastro, como en el log de verdad."""
    return tramo.leer_log(
        "\n".join(
            f"2026-12-25 00:{i:02}:00 ERROR   La vuelta ha fallado\n"
            "Traceback (most recent call last):\n"
            '  File "/app/scripts/ingesta.py", line 43, in main\n'
            f"{causa}"
            for i, causa in enumerate(causas)
        )
    )


def test_quedarse_sin_red_no_suspende_por_mucho_que_dure() -> None:
    """El 28-12-2026, Windows tardó casi una hora en conectarse al salir de la suspensión."""
    sin_red = f"RuntimeError: Ningún nodo dio los eventos: {SIN_CONECTAR}; {SIN_CONECTAR}"
    [h] = tramo.revisar_avisos(fallidas_por(*[sin_red] * 50))
    assert not h.grave
    assert h.texto == "50 x «La vuelta ha fallado: sin red» (la primera, 25-12 00:00)"
    # No cuenta en una racha de las otras, pero tampoco la corta
    otro = "KeyError: 'x'"
    assert not graves(tramo.revisar_avisos(fallidas_por(otro, sin_red, otro)))
    assert graves(tramo.revisar_avisos(fallidas_por(otro, sin_red, otro, otro)))


@pytest.mark.parametrize(
    "causa",
    [
        "KeyError: 'x'",
        f"RuntimeError: Ningún nodo dio los eventos: {SIN_CONECTAR}; HTTP 429",
        "RuntimeError: Ningún nodo dio los eventos: fallo de red (ReadTimeout)",
        f"RuntimeError: Ningún nodo dio los eventos: {SIN_CONECTAR}\n\n"
        "During handling of the above exception, another exception occurred:\n\n"
        "Traceback (most recent call last):\nValueError: raro",
    ],
    ids=["del programa", "un nodo contestó", "se conectó", "vale el último error"],
)
def test_si_no_es_solo_la_red_tres_seguidas_suspenden(causa: str) -> None:
    assert not graves(tramo.revisar_avisos(fallidas_por(causa, causa)))
    assert graves(tramo.revisar_avisos(fallidas_por(causa, causa, causa)))


def test_la_deuda_que_no_cuadra_en_una_foto_del_tramo_suspende_aunque_sea_posterior() -> None:
    deuda = "La deuda de 3 mercados no coincide con la del contrato: pueden faltar eventos"
    foto_de = "Fotos en los bloques {} (Morpho) y {} (Aave): 5 calculadas"
    pasado = 10 * 24 * 3600  # recuperada mucho después del tramo
    registros = log(
        (pasado, "INFO", foto_de.format(102, 102)),
        (pasado, "ERROR", deuda),
        (pasado + 60, "INFO", foto_de.format(900, 900)),
        (pasado + 60, "ERROR", deuda),  # de una foto de fuera del tramo
    )
    [texto] = graves(tramo.revisar_desajustes(tres_horas(), registros))
    assert texto == "1 fotos con deuda que no cuadra (la primera, hecha el 04-01 00:00)"
    assert tramo.revisar_desajustes(tres_horas(), registros[2:]) == []
    # Los avisos generales no la cuentan dos veces
    assert tramo.revisar_avisos(registros) == []


def test_una_foto_que_no_consta_en_el_log_suspende() -> None:
    """Hecha a mano, taparía una hora en la que la ingesta no la hizo."""
    registros = log((0, "INFO", "Fotos en los bloques 1,100 (Morpho) y 101 (Aave): 5 calculadas"))
    filas = [
        foto(0)._replace(bloques=frozenset({1100})),
        foto(0, "aave")._replace(bloques=frozenset({101})),
    ]
    assert tramo.revisar_autoria(filas, registros) == []
    [texto] = graves(tramo.revisar_autoria([*filas, foto(2)], registros))
    assert texto.startswith("La foto de las 25-12 02:00 no consta")
    # Tienen que constar todos los bloques de la hora, no solo alguno
    con_otra = filas[0]._replace(momentos=2, bloques=frozenset({1100, 555}))
    assert graves(tramo.revisar_autoria([con_otra], registros))


# ----------------------------------------------------------------- Windows, contenedores y copias

ENERGIA = "Microsoft-Windows-Kernel-Power"


def test_se_leen_los_eventos_que_saca_el_guion() -> None:
    linea = "105;Microsoft-Windows-Kernel-Power;2026-12-25T00:00:00.1234567Z;false"
    evento = tramo.leer_evento(linea)
    assert (evento.id, evento.proveedor, evento.con_corriente) == (105, ENERGIA, False)
    assert evento.hora.replace(microsecond=0) == DESDE
    enchufado = tramo.leer_evento(f"105;{ENERGIA};2026-12-25T00:00:00Z;true")
    assert enchufado.con_corriente is True
    assert tramo.leer_evento("6005;EventLog;2026-12-25T00:00:00Z;").con_corriente is None


@pytest.mark.parametrize(
    "numero, proveedor",
    [(41, ENERGIA), (1074, "User32"), (6005, "EventLog"), (6006, "EventLog"), (6008, "EventLog")],
)
def test_un_reinicio_de_windows_solo_se_mira(numero: int, proveedor: str) -> None:
    hallazgos = tramo.revisar_windows([EventoWindows(numero, proveedor, DESDE, None)])
    assert para_mirar(hallazgos) and not graves(hallazgos)


def test_suspensiones_y_desenchufes_hay_que_mirarlos() -> None:
    eventos = [
        EventoWindows(42, ENERGIA, DESDE + HORA, None),
        EventoWindows(506, ENERGIA, DESDE, None),
        EventoWindows(507, ENERGIA, DESDE + MIN, None),  # salir no es otra suspensión
        EventoWindows(105, ENERGIA, DESDE, False),
        EventoWindows(105, ENERGIA, DESDE, True),  # enchufar no es nada
        EventoWindows(41, "otro programa", DESDE, None),  # el mismo número, de otro
    ]
    hallazgos = tramo.revisar_windows(eventos)
    assert not graves(hallazgos)
    assert para_mirar(hallazgos) == [
        "El portátil se desenchufó a las 25-12 00:00",
        "El portátil entró en suspensión (la primera vez, a las 25-12 00:00)",
    ]


def energia(numero: int, segundos: int, proveedor: str = ENERGIA) -> EventoWindows:
    return EventoWindows(numero, proveedor, DESDE + timedelta(seconds=segundos), None)


def periodos(*eventos: EventoWindows) -> list[tuple[datetime, datetime]]:
    return tramo.periodos_en_suspension(eventos, DESDE, DESDE + HORA)


def test_de_las_entradas_y_salidas_salen_los_ratos_en_suspension() -> None:
    # Como sale en el visor: a veces sale y vuelve a entrar en el mismo instante
    assert periodos(energia(506, 60), energia(507, 120), energia(506, 120), energia(507, 900)) == [
        rato(60, 120),
        rato(120, 900),
    ]
    # La suspensión clásica, y dos entradas seguidas: vale la primera
    assert periodos(energia(42, 60), energia(506, 90), energia(107, 120)) == [rato(60, 120)]
    assert periodos(energia(506, 60), energia(105, 70), energia(507, 80, "otro")) == [
        rato(60, 3_600)  # sigue dentro al acabar
    ]


def test_una_suspension_empezada_antes_del_tramo_cuenta_desde_el_principio() -> None:
    assert periodos(energia(507, 60)) == [rato(0, 60)]
    # Una salida suelta después no es otra suspensión
    assert periodos(energia(506, 60), energia(507, 90), energia(507, 900)) == [rato(60, 90)]


FINAL = DESDE + 72 * HORA


def contenedor(
    arranque: str = "2026-12-24T23:22:13.622510814Z",
    reinicios: int = 0,
    sin_memoria: bool = False,
    en_marcha: bool = True,
    salud: str = "healthy",
    parada: str = "0001-01-01T00:00:00Z",  # lo que dice Docker si no se ha parado nunca
) -> dict[str, object]:
    estado = {
        "StartedAt": arranque,
        "FinishedAt": parada,
        "OOMKilled": sin_memoria,
        "Running": en_marcha,
        "Health": {"Status": salud},
    }
    return {"Name": "/vigia-ingesta", "RestartCount": reinicios, "State": estado}


def inspeccionar(c: dict[str, object], ahora: datetime = DESDE + HORA) -> list[Hallazgo]:
    return tramo.revisar_contenedores([c], DESDE, FINAL, ahora)


@pytest.mark.parametrize(
    "bueno",
    [
        contenedor(),
        contenedor(reinicios=1),  # se reinició antes del tramo
        contenedor(arranque="2026-12-25T00:00:00Z"),
        contenedor(salud="starting"),
    ],
    ids=["sano", "reiniciado antes", "justo al empezar", "arrancando"],
)
def test_un_contenedor_de_antes_del_tramo_y_sano_esta_bien(bueno: dict[str, object]) -> None:
    assert inspeccionar(bueno) == []


@pytest.mark.parametrize(
    "malo",
    [
        contenedor(arranque="2026-12-25T00:00:01Z"),
        contenedor(sin_memoria=True),
        contenedor(en_marcha=False),
        contenedor(salud="unhealthy"),
    ],
    ids=["recreado", "sin memoria", "parado", "unhealthy"],
)
def test_un_contenedor_tocado_o_enfermo_se_apunta(malo: dict[str, object]) -> None:
    [h] = inspeccionar(malo)
    assert h.texto.startswith("vigia-ingesta ")
    assert h.grave is bool(malo["State"]["OOMKilled"])  # type: ignore[index]


def test_se_miran_todos_los_contenedores() -> None:
    db = contenedor() | {"Name": "/vigia-db"}
    malo = contenedor(sin_memoria=True)
    [texto] = graves(tramo.revisar_contenedores([db, malo], DESDE, FINAL, DESDE + HORA))
    assert texto.startswith("vigia-ingesta ")


def test_una_parada_dentro_del_tramo_se_apunta_aunque_arranque_despues() -> None:
    parado = contenedor(arranque="2026-12-28T00:10:00Z", parada="2026-12-27T23:40:00Z")
    hallazgos = inspeccionar(parado, FINAL + HORA)
    assert "vigia-ingesta se paró a las 27-12 23:40, dentro del tramo" in para_mirar(hallazgos)
    assert not graves(hallazgos)
    antes = contenedor(parada="2026-12-24T23:22:00Z")
    assert inspeccionar(antes) == []
    despues = contenedor(parada="2026-12-28T00:10:00Z")
    assert not graves(inspeccionar(despues, FINAL + HORA))


def test_sin_memoria_suspende_tambien_con_el_tramo_terminado() -> None:
    assert graves(inspeccionar(contenedor(sin_memoria=True), FINAL + HORA))


def test_se_dice_si_docker_lo_reinicio_dentro_del_tramo() -> None:
    [texto] = para_mirar(inspeccionar(contenedor(arranque="2026-12-25T00:30:00Z", reinicios=2)))
    assert texto.endswith("dentro del tramo (Docker lo ha reiniciado 2 veces)")


def test_con_el_tramo_terminado_lo_que_pase_ahora_no_suspende() -> None:
    despues = FINAL + HORA
    reiniciado = contenedor(arranque="2026-12-28T00:30:00Z")
    hallazgos = inspeccionar(reiniciado, despues)
    assert not graves(hallazgos)
    assert para_mirar(hallazgos) == ["vigia-ingesta arrancó a las 28-12 00:30, pasado el tramo"]
    assert inspeccionar(contenedor(en_marcha=False), despues) == []
    assert inspeccionar(contenedor(salud="unhealthy"), despues) == []


@pytest.mark.parametrize(
    "linea",
    [
        'PANIC:  could not write to file "pg_wal/xlogtemp.1"',
        'ERROR:  could not extend file "base/1/2": No space left on device',
        "ERROR:  out of memory",
    ],
    ids=["panic", "disco lleno", "sin memoria"],
)
def test_cada_fallo_grave_de_la_base_de_datos_suspende(linea: str) -> None:
    assert len(graves(tramo.revisar_log_bd(linea))) == 1


@pytest.mark.parametrize(
    "linea",
    [
        "LOG:  starting PostgreSQL 16.16",
        "LOG:  database system was not properly shut down; automatic recovery in progress",
    ],
    ids=["arranque", "apagado sucio"],
)
def test_arranques_y_apagados_de_la_base_de_datos_solo_se_miran(linea: str) -> None:
    hallazgos = tramo.revisar_log_bd(linea)
    assert len(para_mirar(hallazgos)) == 1 and not graves(hallazgos)


def test_del_log_de_la_base_de_datos_solo_importa_lo_grave() -> None:
    texto = (
        "2026-12-25 00:00:00 UTC [1] LOG:  checkpoint complete\n"
        '2026-12-25 00:00:01 UTC [9] ERROR:  relation "tipo_inventado" does not exist\n'
    )
    assert tramo.revisar_log_bd(texto) == []


def test_con_una_copia_al_dia_no_hay_nada_que_decir() -> None:
    texto = "2026-12-25T23:36:00 Copia hecha\n2026-12-26T23:40:00 Copia hecha\n"
    assert tramo.revisar_log_copias(texto, DESDE, FINAL - 20 * HORA) == []


def test_una_copia_fallida_o_un_dia_sin_copia_hay_que_mirarlos() -> None:
    fallida_y_hecha = (
        "2026-12-25T12:00:00 LA COPIA HA FALLADO: se volverá a intentar en una hora\n"
        "2026-12-25T13:00:00 Copia hecha\n"
    )
    hallazgos = tramo.revisar_log_copias(fallida_y_hecha, DESDE, DESDE + 20 * HORA)
    assert len(para_mirar(hallazgos)) == 1 and not graves(hallazgos)
    ninguna = tramo.revisar_log_copias("", DESDE, FINAL)
    assert para_mirar(ninguna) == ["72 h sin ninguna copia desde las 25-12 00:00"]
    assert not graves(ninguna)


def test_sin_copia_se_aguantan_26_horas() -> None:
    texto = "2026-12-25T00:00:00 Copia hecha\n"
    assert tramo.revisar_log_copias(texto, DESDE, DESDE + 26 * HORA) == []
    assert para_mirar(tramo.revisar_log_copias(texto, DESDE, DESDE + 27 * HORA))


# ----------------------------------------------------------------------------------------- eventos


def cadena(horas: dict[int, int]) -> tuple[LectorMarcas, list[int]]:
    """Un nodo cuyo bloque ``n`` tiene la hora ``horas[n]``, y los bloques que se le piden."""
    pedidos: list[int] = []

    def leer(numeros: Sequence[int]) -> dict[int, int]:
        pedidos.extend(numeros)
        return {n: horas[n] for n in numeros}

    return leer, pedidos


def test_los_eventos_se_comparan_por_trozos_y_sin_saltarse_ninguno() -> None:
    cadena_de_verdad = [(bloque, "x") for bloque in range(10, 31)]
    pedidos: list[tuple[int, int]] = []

    def del_nodo(a: int, b: int) -> list[tuple[int, str]]:
        pedidos.append((a, b))
        return [e for e in cadena_de_verdad if a <= e[0] <= b]

    def de_la_bd(a: int, b: int) -> list[tuple[int, str]]:
        # Le faltan los de los bloques 12, 13 y 30, y le sobra uno repetido en el 25
        mios = [e for e in cadena_de_verdad if e[0] not in (12, 13, 30)]
        return [e for e in [*mios, (25, "x")] if a <= e[0] <= b]

    total, faltan, sobran = tramo.comparar_eventos(del_nodo, de_la_bd, 10, 30, trozo=8)
    assert (total, len(faltan), sobran) == (21, 3, [(25, "x")])
    assert pedidos == [(10, 17), (18, 25), (26, 30)]
    # El último trozo puede ser de un solo bloque
    otra_vez = tramo.comparar_eventos(del_nodo, de_la_bd, 10, 30, trozo=10)
    assert otra_vez == (total, faltan, sobran)


def test_se_compara_hasta_donde_haya_algo_definitivo() -> None:
    # Un bloque por segundo; el 100 es el primero del tramo y el 3_700, el primero de después
    inicio = int(DESDE.timestamp()) - 100
    leer, _ = cadena({n: inicio + n for n in range(10_000)})
    fin = DESDE + HORA

    def rango(tope: int) -> tuple[int, int, datetime] | None:
        return tramo.rango_a_comparar(leer, DESDE, fin, tope)

    assert rango(99) is None
    assert rango(100) == (100, 100, DESDE)
    assert rango(1_000) == (100, 1_000, DESDE + 900 * SEGUNDO)
    assert rango(3_699) == (100, 3_699, fin - SEGUNDO)
    assert rango(3_700) == (100, 3_699, fin)
    assert rango(5_000) == (100, 3_699, fin + 1_300 * SEGUNDO)


FINAL = DESDE + 72 * HORA
SUSPENDE = Hallazgo(True, "x")
AVISA = Hallazgo(False, "y")


def test_con_un_fallo_el_tramo_no_va_bien() -> None:
    assert tramo.veredicto([SUSPENDE, AVISA], FINAL, FINAL + HORA, [FINAL]) == (
        False,
        "Resultado: 1 fallos (cosas que mirar: 1)",
    )


def test_a_medias_va_bien_de_momento_aunque_no_se_haya_comparado() -> None:
    assert tramo.veredicto([AVISA], FINAL, DESDE + HORA, []) == (
        True,
        "Resultado: sin fallos de momento (cosas que mirar: 1); faltan 71 h",
    )


@pytest.mark.parametrize(
    "comparados, visto",
    [
        ([], "ninguno"),
        ([FINAL, None], "no con todos los nodos"),
        ([FINAL + MIN, FINAL - SEGUNDO], "solo hasta las 27-12 23:59"),
    ],
)
def test_terminado_no_se_da_por_bueno_sin_comparar_todos_los_eventos(
    comparados: list[datetime | None], visto: str
) -> None:
    bien, linea = tramo.veredicto([AVISA], FINAL, FINAL, comparados)
    assert not bien
    assert linea.startswith("Resultado: incompleto (cosas que mirar: 1).")
    assert f"Eventos comparados: {visto}." in linea
    assert "docker start vigia-ingesta" in linea and "sin reconstruirla" in linea


def test_terminado_y_comparado_entero_va_bien() -> None:
    assert tramo.veredicto([AVISA], FINAL, FINAL, [FINAL, FINAL + MIN]) == (
        True,
        "Resultado: sin fallos (cosas que mirar: 1)",
    )


def test_un_hueco_que_empieza_dentro_del_tramo_se_mide_entero() -> None:
    fin = DESDE + HORA
    hasta_las_35 = [vuelta(s) for s in range(0, 35 * 60 + 1, 60)]
    vuelve_a_las_9 = [vuelta(s) for s in range(9 * 3_600, 9 * 3_600 + 300, 60)]
    registros = log(*hasta_las_35, *vuelve_a_las_9)
    hallazgos = tramo.revisar_latido(registros, DESDE, fin, ahora=DESDE + 10 * HORA)
    assert para_mirar(hallazgos) == ["505 min sin vueltas desde las 25-12 00:35"]
    # Si no ha vuelto, hasta ahora
    hallazgos = tramo.revisar_latido(log(*hasta_las_35), DESDE, fin, ahora=DESDE + 70 * MIN)
    assert para_mirar(hallazgos) == ["35 min sin vueltas desde las 25-12 00:35"]


def test_una_parada_hecha_ya_pasado_el_tramo_no_cuenta() -> None:
    # La última vuelta, 150 s antes del final, que es lo que puede tardar una
    registros = log(*(vuelta(s) for s in range(30, 3_451, 60)))
    assert tramo.revisar_latido(registros, DESDE, DESDE + HORA, ahora=DESDE + 10 * HORA) == []


def revision(momento: datetime) -> str:
    return f"{momento:%Y-%m-%d %H:%M:%S} INFO    Mercados de Morpho: 1 ok"


def arranques(*momentos: datetime) -> list[str]:
    registros = tramo.leer_log("\n".join(map(revision, momentos)))
    return para_mirar(tramo.revisar_arranques(registros, DESDE, FINAL))


def test_dos_revisiones_de_mercados_seguidas_delatan_un_arranque() -> None:
    anterior = DESDE - 38 * MIN
    assert arranques(anterior, anterior + 24 * HORA, anterior + 48 * HORA + MIN) == []
    # Arrancó a las 15:00 del primer día, y desde ahí revisa a esa hora
    assert arranques(anterior, DESDE + 15 * HORA, DESDE + 39 * HORA) == [
        "La ingesta volvió a arrancar a las 25-12 15:00"
    ]
    # Lo de antes del tramo y lo de después no cuentan
    assert arranques(DESDE - 30 * HORA, DESDE - 20 * HORA, DESDE + 4 * HORA) == []
    assert arranques(FINAL - HORA, FINAL + HORA) == []


def test_lo_apuntado_pasado_el_tramo_solo_se_ensena() -> None:
    registros = log(fallida(3_660), fallida(3_720), fallida(3_780))
    hallazgos = tramo.revisar_avisos(registros, DESDE + HORA)
    assert not graves(hallazgos) and len(para_mirar(hallazgos)) == 1
    # Lo de justo al final todavía es del tramo
    assert graves(tramo.revisar_avisos(log((3_600, "ERROR", "Algo")), DESDE + HORA))


def test_las_horas_posteriores_a_la_ultima_foto_estan_por_recuperar() -> None:
    horas = [DESDE + n * HORA for n in range(4)]
    assert tramo.separar_pendientes(horas, DESDE + HORA) == (horas[:2], horas[2:])
    assert tramo.separar_pendientes(horas, DESDE + 9 * HORA) == (horas, [])
    assert tramo.separar_pendientes(horas, None) == ([], horas)


def test_terminado_con_fotos_por_recuperar_no_se_da_por_bueno() -> None:
    bien, linea = tramo.veredicto([AVISA], FINAL, FINAL, [FINAL], pendientes=5)
    assert not bien
    assert "Quedan 5 horas sin foto" in linea
    # A medias, es lo normal
    assert tramo.veredicto([AVISA], FINAL, DESDE + HORA, [], pendientes=5)[0]
