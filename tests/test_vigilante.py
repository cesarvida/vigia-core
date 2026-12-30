"""Tests de los avisos al operador: cuándo avisa, cuándo se calla y qué recuerda.

El equipo de mentira (``Equipo``) tiene los dos relojes. Suspendido, solo corre el de pared.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from vigia import progreso
from vigia.alerts.telegram import NoEntregado
from vigia.bd import Conexion
from vigia.calidad import Control, informes
from vigia.calidad.informes import Informe
from vigia.config import BASE
from vigia.indexer import fotografiar
from vigia.vigilante import ARREGLADO, LIMITES, MARGEN, Lectura, Medida, Vigilante, cargar, leer

MIN, HORA = 60, 3600
LIMITE = LIMITES["ingesta"]
INICIO = datetime(2026, 12, 27, 5, 0, tzinfo=UTC)  # las 6 de la mañana en España


class Equipo:
    """Un equipo que se enciende, se suspende, se apaga y se queda sin Internet."""

    def __init__(self, tmp_path: Path) -> None:
        self.ruta = tmp_path / "avisos" / "memoria.json"
        self.pared = INICIO.timestamp()
        self.reloj = 1000.0
        self.bloque = 0
        self.ingesta = True  # ¿avanza?
        self.base = True  # ¿contesta?
        self.internet = True
        self.rechaza = False  # hay conexión, pero los mensajes no llegan
        self.otras: list[Medida] = []
        self.informes: list[Informe] = []
        self.resumen: list[str] = []
        self.mensajes: list[str] = []
        self.encender()

    def encender(self) -> None:
        self.vigilante = Vigilante(
            self.mirar, self, self.ruta, reloj=lambda: self.reloj, pared=lambda: self.pared
        )

    def mirar(self, _ahora: datetime, desde: datetime) -> Lectura:
        if not self.base:
            raise psycopg.OperationalError("no contesta")
        ingesta = Medida("ingesta", str(self.bloque), "Ingesta parada", "Ingesta en marcha")
        base = Medida("base de datos", None, "", "Base de datos en marcha")
        nuevos = [i for i in self.informes if i.intento > desde]
        return Lectura([base, ingesta, *self.otras], nuevos, self.resumen)

    def enviar(self, texto: str) -> None:
        if self.rechaza or not self.internet:
            raise NoEntregado("sin red")
        self.mensajes.append(texto)

    def contesta(self) -> bool:
        return self.internet

    def pasan(self, segundos: float) -> None:
        """Despierto, con una vuelta por minuto."""
        for _ in range(int(segundos // MIN)):
            self.reloj += MIN
            self.pared += MIN
            if self.ingesta and self.base and self.internet:
                self.bloque += 1
            self.vigilante.vuelta()

    def dormir(self, segundos: float) -> None:
        self.pared += segundos

    def apagar(self, segundos: float) -> None:
        self.pared += segundos
        self.reloj = 5.0
        self.encender()

    def nuevos(self) -> list[str]:
        mensajes, self.mensajes = self.mensajes, []
        return mensajes


@pytest.fixture
def equipo(tmp_path: Path) -> Equipo:
    return Equipo(tmp_path)


def test_con_todo_bien_no_dice_nada(equipo: Equipo) -> None:
    equipo.pasan(5 * HORA)
    assert equipo.nuevos() == []


def test_un_aviso_al_pararse_y_otro_al_arreglarse(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    equipo.ingesta = False
    equipo.pasan(LIMITE - MIN)
    assert equipo.nuevos() == []
    equipo.pasan(MIN)
    assert equipo.nuevos() == [
        f"🔴 Ingesta parada. Lleva {LIMITE // MIN} min así con el equipo encendido y con Internet.",
    ]
    equipo.pasan(10 * HORA)  # no lo repite
    assert equipo.nuevos() == []
    equipo.ingesta = True
    equipo.pasan(ARREGLADO - MIN)
    assert equipo.nuevos() == []
    equipo.pasan(2 * MIN)
    assert equipo.nuevos() == ["🟢 Arreglado. Ingesta en marcha."]
    equipo.pasan(HORA)
    assert equipo.nuevos() == []


def test_lo_que_falla_a_ratos_no_manda_dos_mensajes_cada_vez(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    for _ in range(10):
        equipo.ingesta = False
        equipo.pasan(LIMITE + 3 * MIN)
        equipo.ingesta = True
        equipo.pasan(3 * MIN)
    assert len(equipo.nuevos()) == 1


def test_suspender_no_es_una_averia(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    for _ in range(20):
        equipo.dormir(9 * HORA)
        equipo.ingesta = False  # al despertar, unos minutos poniéndose al día
        equipo.pasan(LIMITE - MIN)
        equipo.ingesta = True
        equipo.pasan(MIN)
    assert equipo.nuevos() == []


def test_una_siesta_corta_tambien_abre_margen(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    equipo.ingesta = False
    equipo.pasan(LIMITE - MIN)
    equipo.dormir(30 * MIN)
    equipo.pasan(3 * MIN)
    equipo.ingesta = True
    equipo.pasan(HORA)
    assert equipo.nuevos() == []


def test_dormir_no_cuenta_aunque_el_reloj_monotono_no_se_pare(equipo: Equipo) -> None:
    """Fuera de Docker, en Windows, sigue corriendo con el equipo suspendido."""
    equipo.otras = [Medida("fotos", "las 13:00", "Sin fotos", "Hay fotos")]
    equipo.pasan(HORA)
    equipo.dormir(9 * HORA)
    equipo.reloj += 9 * HORA
    equipo.pasan(30 * MIN)
    assert equipo.nuevos() == []


def test_apagar_no_es_una_averia(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    for _ in range(20):
        equipo.apagar(15 * HORA)
        equipo.ingesta = False
        equipo.pasan(9 * MIN)
        equipo.ingesta = True
        equipo.pasan(MIN)
    assert equipo.nuevos() == []


@pytest.mark.parametrize("parar", [Equipo.dormir, Equipo.apagar])
def test_si_al_volver_no_arranca_se_avisa(
    equipo: Equipo, parar: Callable[[Equipo, float], None]
) -> None:
    equipo.pasan(HORA)
    parar(equipo, 9 * HORA)
    equipo.ingesta = False
    equipo.pasan(max(MARGEN, LIMITE) - MIN)
    assert equipo.nuevos() == []
    equipo.pasan(2 * MIN)
    assert len(equipo.nuevos()) == 1


def test_el_plazo_sigue_contando_aunque_se_apague_cada_poco(equipo: Equipo) -> None:
    """Con el equipo encendido media hora al día, dos horas sin fotos son cuatro días."""
    equipo.otras = [Medida("fotos", "las 13:00", "Sin fotos", "Hay fotos", ("ingesta",))]
    equipo.pasan(MIN)
    for _ in range(3):
        equipo.pasan(30 * MIN)
        equipo.apagar(23 * HORA)
    equipo.pasan(28 * MIN)
    assert equipo.nuevos() == []
    equipo.pasan(MIN)
    assert equipo.nuevos() == [
        "🔴 Sin fotos. Lleva 2 h así con el equipo encendido y con Internet."
    ]


def test_una_averia_avisada_antes_de_apagar_se_da_por_arreglada_al_volver(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    equipo.ingesta = False
    equipo.pasan(LIMITE)
    assert len(equipo.nuevos()) == 1
    equipo.apagar(8 * HORA)
    equipo.ingesta = True
    equipo.pasan(ARREGLADO + 2 * MIN)
    assert equipo.nuevos() == ["🟢 Arreglado. Ingesta en marcha."]


def test_con_la_base_de_datos_caida_un_solo_aviso(equipo: Equipo) -> None:
    equipo.otras = [Medida("fotos", "13:00", "Sin fotos", "Hay fotos", ("ingesta",))]
    equipo.pasan(HORA)
    equipo.base = False
    equipo.pasan(2 * MIN)
    assert equipo.nuevos() == []
    equipo.pasan(10 * HORA)
    [aviso] = equipo.nuevos()
    assert aviso.startswith("🔴 La base de datos no contesta")
    equipo.base = True
    equipo.pasan(ARREGLADO + MIN)
    assert equipo.nuevos() == ["🟢 Arreglado. Base de datos en marcha."]


def test_el_log_dice_por_que_no_contesta_la_base_de_datos(
    equipo: Equipo, caplog: pytest.LogCaptureFixture
) -> None:
    equipo.base = False
    equipo.pasan(MIN)
    [aviso] = caplog.records
    assert aviso.getMessage() == "La base de datos no contesta (OperationalError): no contesta"


def test_la_base_de_datos_no_se_da_por_arreglada_mientras_esta_caida(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    for caida, bien in ((4, 18), (6, 30)):
        equipo.base = False
        equipo.pasan(caida * MIN)
        equipo.base = True
        equipo.pasan(bien * MIN)
    [aviso, arreglo] = equipo.nuevos()
    assert aviso.startswith("🔴 La base de datos no contesta")
    assert arreglo == "🟢 Arreglado. Base de datos en marcha."


def test_con_la_ingesta_parada_lo_que_depende_de_ella_no_cuenta(equipo: Equipo) -> None:
    fotos = Medida("fotos", "13:00", "Sin fotos", "Hay fotos", ("ingesta",))
    faltan = Medida("informes", "faltan", "Sin informes", "Hay informes", ("ingesta", "fotos"))
    equipo.otras = [fotos, faltan]
    equipo.ingesta = False
    equipo.pasan(48 * HORA)
    assert equipo.nuevos() == [
        f"🔴 Ingesta parada. Lleva {LIMITE // MIN} min así con el equipo encendido y con Internet.",
    ]


def test_en_pausa_no_cuenta(equipo: Equipo) -> None:
    equipo.otras = [Medida("mercados", "1", "Sin revisar", "Revisados", pausa=True)]
    equipo.pasan(60 * HORA)
    assert equipo.nuevos() == []


def test_lo_que_falta_se_arregla_cuando_deja_de_faltar(equipo: Equipo) -> None:
    equipo.otras = [Medida("copia", "falta", "Falta la copia", "Copia hecha")]
    equipo.pasan(LIMITES["copia"] + MIN)
    assert equipo.nuevos() == ["🔴 Falta la copia. Lleva 2 h así con el equipo encendido."]
    equipo.otras = [Medida("copia", None, "Falta la copia", "Copia hecha")]
    equipo.pasan(ARREGLADO + MIN)
    assert equipo.nuevos() == ["🟢 Arreglado. Copia hecha."]


def test_sin_internet_no_llegan_mensajes_viejos_al_volver(equipo: Equipo) -> None:
    """Sin Internet la ingesta también se para. Al volver se recupera, y no hay nada que decir."""
    equipo.pasan(HORA)
    equipo.internet = False
    equipo.pasan(3 * HORA)
    equipo.internet = True
    equipo.pasan(2 * HORA)
    assert equipo.nuevos() == []


@pytest.mark.parametrize("corte", [2, 4, 9, 14, 20, 60])
@pytest.mark.parametrize("recien_encendido", [False, True])
def test_un_corte_de_internet_no_es_una_averia(
    equipo: Equipo, corte: int, recien_encendido: bool
) -> None:
    """Aunque la conexión vuelva justo antes de que tocara avisar: el corte se ve en cada vuelta, no
    al ir a escribir."""
    equipo.pasan(15 * MIN)
    if recien_encendido:
        equipo.apagar(8 * HORA)
    equipo.internet = False
    equipo.pasan(corte * MIN)
    equipo.internet, equipo.ingesta = True, False  # tarda un poco en volver a traer bloques
    equipo.pasan(3 * MIN)
    equipo.ingesta = True
    equipo.pasan(HORA)
    assert equipo.nuevos() == []


def test_lo_que_no_se_ha_podido_enviar_sale_despues_y_una_vez(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    equipo.ingesta = False
    equipo.pasan(HORA)
    equipo.nuevos()
    equipo.rechaza, equipo.ingesta = True, True
    equipo.informes = [informe(26, informes.MAL, INICIO + timedelta(hours=1))]
    equipo.resumen = ["Última copia: ninguna"]
    equipo.pasan(3 * HORA)
    assert equipo.nuevos() == []
    equipo.rechaza = False
    equipo.pasan(HORA)
    assert equipo.nuevos() == [
        "🟢 Arreglado. Ingesta en marcha.",
        "🔴 Informe del 26-12: FALLO. No pasan: Fotos.",
        "🔴 Informes en FALLO: 2026-12-26.\nÚltima copia: ninguna",
    ]


def test_si_al_volver_internet_sigue_mal_se_avisa(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    equipo.internet = equipo.ingesta = False
    equipo.pasan(3 * HORA)
    equipo.internet = True
    equipo.pasan(LIMITE - MIN)
    assert equipo.nuevos() == []
    equipo.pasan(MIN)
    assert len(equipo.nuevos()) == 1


def con_cortes(equipo: Equipo, vueltas: int, con_red: int, sin_red: int) -> None:
    """``vueltas`` veces: tantos minutos con conexión y tantos sin ella."""
    for _ in range(vueltas):
        equipo.internet = True
        equipo.pasan(con_red * MIN)
        equipo.internet = False
        equipo.pasan(sin_red * MIN)
    equipo.internet = True


@pytest.mark.parametrize(("con_red", "sin_red"), [(9, 1), (5, 5), (1, 1), (2, 30)])
def test_muchos_cortes_no_esconden_una_averia(equipo: Equipo, con_red: int, sin_red: int) -> None:
    """Antes, cada reconexión abría 10 minutos sin avisos: con cortes seguidos no salía ninguno."""
    equipo.pasan(HORA)
    equipo.ingesta = False
    con_cortes(equipo, LIMITE // MIN // con_red + 1, con_red, sin_red)
    [aviso] = equipo.nuevos()
    assert aviso.startswith("🔴 Ingesta parada")


def test_con_cortes_se_avisa_igual_de_lo_que_no_necesita_internet(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    equipo.base = False
    con_cortes(equipo, 3, 1, 1)
    [aviso] = equipo.nuevos()
    assert aviso.startswith("🔴 La base de datos no contesta")


@pytest.mark.parametrize(("con_red", "sin_red"), [(9, 1), (5, 5), (3, 20)])
def test_muchos_cortes_no_dan_avisos_falsos(equipo: Equipo, con_red: int, sin_red: int) -> None:
    """La ingesta avanza cuando hay red. Tras cada corte, un par de minutos poniéndose al día."""
    equipo.pasan(15 * MIN)
    for _ in range(12):
        equipo.internet, equipo.ingesta = True, False
        equipo.pasan((con_red - 1) * MIN if con_red < 4 else 2 * MIN)
        equipo.ingesta = True
        equipo.pasan((1 if con_red < 4 else con_red - 2) * MIN)
        equipo.internet = False
        equipo.pasan(sin_red * MIN)
    assert equipo.nuevos() == []


def test_sin_internet_no_se_da_nada_por_arreglado(equipo: Equipo) -> None:
    equipo.pasan(HORA)
    equipo.ingesta = False
    equipo.pasan(LIMITE)
    assert len(equipo.nuevos()) == 1
    equipo.ingesta = True
    equipo.pasan(MIN)
    equipo.internet = False
    equipo.pasan(3 * HORA)
    equipo.internet = True
    equipo.pasan(ARREGLADO - 2 * MIN)
    assert equipo.nuevos() == []
    equipo.pasan(2 * MIN)
    assert equipo.nuevos() == ["🟢 Arreglado. Ingesta en marcha."]


def test_tras_un_corte_el_resumen_espera_a_que_la_ingesta_avance(equipo: Equipo) -> None:
    equipo.pasan(5 * HORA)  # ya son las 11 en España
    equipo.internet = False
    equipo.pasan(3 * HORA)
    equipo.resumen = ["Último evento: hace 0 min"]
    equipo.internet, equipo.ingesta = True, False
    for foto in ("8:00", "9:00"):  # que avance otra cosa no basta
        equipo.otras = [Medida("fotos", foto, "No salen las fotos", "Salen")]
        equipo.pasan(3 * MIN)
    assert equipo.nuevos() == []
    equipo.ingesta = True
    equipo.pasan(MIN)
    assert equipo.nuevos() == ["🟢 Vigía funciona.\nÚltimo evento: hace 0 min"]


@pytest.mark.parametrize("apagado", [False, True])
def test_el_resumen_no_dice_que_funciona_justo_antes_del_aviso(
    equipo: Equipo, apagado: bool
) -> None:
    """La ingesta se rompe durante un corte o un apagado: primero el aviso y luego el resumen."""
    equipo.pasan(5 * HORA)
    equipo.ingesta = False
    if apagado:
        equipo.apagar(3 * HORA)
    else:
        equipo.internet = False
        equipo.pasan(3 * HORA)
        equipo.internet = True
    equipo.resumen = ["Último evento: hace 3 h"]
    equipo.pasan(HORA)
    aviso, resumen = equipo.nuevos()
    assert aviso.startswith("🔴 Ingesta parada")
    assert resumen == "🔴 Ingesta parada.\nÚltimo evento: hace 3 h"


@pytest.mark.parametrize(("con_red", "sin_red"), [(1, 1), (4, 5), (2, 30)])
def test_con_cortes_todo_el_dia_el_resumen_sale(equipo: Equipo, con_red: int, sin_red: int) -> None:
    con_cortes(equipo, 5 * HORA // MIN // (con_red + sin_red), con_red, sin_red)
    equipo.resumen = ["Última copia: ninguna"]
    con_cortes(equipo, 5, con_red, sin_red)
    assert equipo.nuevos() == ["🟢 Vigía funciona.\nÚltima copia: ninguna"]


@pytest.mark.parametrize("clave", sorted(LIMITES.keys() - {"base de datos", "ingesta"}))
def test_sin_internet_solo_cuenta_lo_que_no_lo_necesita(equipo: Equipo, clave: str) -> None:
    """Horas sin wifi no son una avería de las fotos ni de la copia de fuera; de la local, sí."""
    equipo.otras = [Medida(clave, "falta", "No sale", "Sale")]
    equipo.pasan(HORA)
    equipo.internet = False
    equipo.pasan(LIMITES[clave])
    equipo.internet = True
    equipo.pasan(MIN)
    assert bool(equipo.nuevos()) == (clave == "copia")


def test_los_cortes_quedan_apuntados_en_el_log(
    equipo: Equipo, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    con_cortes(equipo, 2, 5, 3)
    equipo.pasan(MIN)
    assert [r.getMessage() for r in caplog.records] == [
        "Telegram no contesta: sin Internet, caído o clave rechazada",
        "Telegram vuelve a contestar, tras 3 min",
    ] * 2


def informe(dia: int, resultado: str, intento: datetime) -> Informe:
    controles = [Control("Fotos", 24, ["falta una"] if resultado == informes.MAL else [])]
    return Informe(date(2026, 12, dia), resultado, intento, 1, None, controles)


def test_los_informes_en_fallo_se_avisan_una_vez(equipo: Equipo) -> None:
    antiguo = informe(25, informes.MAL, INICIO - timedelta(hours=1))
    equipo.informes = [antiguo]  # de antes de estrenarlo: ya se sabe
    equipo.pasan(HORA)
    assert equipo.nuevos() == []
    ahora = INICIO + timedelta(hours=1)
    bien, mal = informe(26, informes.BIEN, ahora), informe(27, informes.MAL, ahora)
    equipo.informes = [antiguo, bien, mal]
    equipo.pasan(HORA)
    assert equipo.nuevos() == ["🔴 Informe del 27-12: FALLO. No pasan: Fotos."]
    equipo.apagar(HORA)
    equipo.pasan(HORA)
    assert equipo.nuevos() == []
    equipo.informes = [informe(27, informes.BIEN, INICIO + timedelta(hours=5))]
    equipo.pasan(HORA)
    assert equipo.nuevos() == ["🟢 Arreglado. Informe del 27-12: bien."]
    equipo.informes = [informe(27, informes.BIEN, INICIO + timedelta(hours=7))]
    equipo.pasan(HORA)
    assert equipo.nuevos() == []


def test_un_fallo_se_avisa_aunque_el_informe_este_a_medias(equipo: Equipo) -> None:
    controles = [Control("Fotos", 24, ["falta una"]), Control("Aave", 9, [], [], ["sin respuesta"])]
    for hora in (0, 1):  # al repetirlo sale igual: no se dice otra vez
        intento = INICIO + timedelta(hours=hora, minutes=1)
        a_medias = Informe(date(2026, 12, 26), informes.INCOMPLETO, intento, 1, None, controles)
        equipo.informes = [a_medias]
        equipo.pasan(HORA)
    assert equipo.nuevos() == [
        "🔴 Informe del 26-12: incompleto. No pasan: Fotos. Sin mirar del todo: Aave."
    ]


def test_un_informe_a_medias_y_sin_fallos_no_se_avisa(equipo: Equipo) -> None:
    controles = [Control("Aave", 9, [], [], ["sin respuesta"])]
    intento = INICIO + timedelta(minutes=1)
    equipo.informes = [
        Informe(date(2026, 12, 26), informes.INCOMPLETO, intento, 1, None, controles)
    ]
    equipo.pasan(HORA)
    assert equipo.nuevos() == []


def test_no_haber_revisado_nada_es_un_fallo(equipo: Equipo) -> None:
    intento = INICIO + timedelta(minutes=1)
    vacio = [Control("Fotos", 0, [])]
    equipo.informes = [Informe(date(2026, 12, 26), informes.MAL, intento, 1, None, vacio)]
    equipo.pasan(HORA)
    assert equipo.nuevos() == ["🔴 Informe del 26-12: FALLO. No pasan: Fotos."]


def test_el_resumen_sale_una_vez_al_dia_a_su_hora(equipo: Equipo) -> None:
    equipo.resumen = ["Última copia: 2026-12-27"]
    equipo.pasan(3 * HORA - MIN)  # empieza a las 6 en España
    assert equipo.nuevos() == []
    equipo.pasan(MIN)
    bien = "🟢 Vigía funciona.\nÚltima copia: 2026-12-27"
    assert equipo.nuevos() == [bien]
    equipo.pasan(10 * HORA)
    assert equipo.nuevos() == []
    equipo.apagar(24 * HORA)  # encendido más tarde de las 9: sale pasado el margen
    equipo.pasan(9 * MIN)
    assert equipo.nuevos() == []
    equipo.pasan(HORA)
    assert equipo.nuevos() == [bien]


def test_el_resumen_dice_lo_que_sigue_mal(equipo: Equipo) -> None:
    equipo.ingesta = False
    equipo.pasan(HORA)
    equipo.nuevos()
    equipo.resumen = ["Última copia: ninguna"]
    equipo.pasan(3 * HORA)
    assert equipo.nuevos() == ["🔴 Ingesta parada.\nÚltima copia: ninguna"]


@pytest.mark.parametrize("roto", ["", "{", "[]", '{"cuentas": {}}', '{"cuentas": {"x": {"y": 1}}}'])
def test_una_memoria_rota_se_empieza_de_cero(tmp_path: Path, roto: str) -> None:
    ruta = tmp_path / "memoria.json"
    ruta.write_text(roto, encoding="utf-8")
    memoria = cargar(ruta, INICIO)
    assert (memoria.informes_hasta, memoria.cuentas) == (INICIO.isoformat(), {})


# ------------------------------------------------------------------------ con la base de datos


def medidas(con: Conexion, copias: Path, ahora: datetime = INICIO) -> dict[str, Medida]:
    return {m.clave: m for m in leer(con, copias, ahora, INICIO).medidas}


def evento(con: Conexion, bloque: int, ts: datetime, definitivo: bool) -> None:
    con.execute(
        "INSERT INTO events_raw (block, ts, tx_hash, log_index, address, topic0, finalized)"
        " VALUES (%s, %s, %s, 0, %s, %s, %s)",
        (bloque, ts, bloque.to_bytes(32), bytes(20), bytes(32), definitivo),
    )


def foto(con: Conexion, ts: datetime) -> None:
    con.execute(
        "INSERT INTO positions (protocol, market_id, address) VALUES ('aave', 'pool', '0x1')"
        " ON CONFLICT DO NOTHING"
    )
    con.execute(
        "INSERT INTO positions_snapshot (ts, position_id, block, hf)"
        " SELECT %s, id, 1, 2 FROM positions LIMIT 1",
        (ts,),
    )


def test_la_base_vacia_se_puede_mirar(con: Conexion, tmp_path: Path) -> None:
    vistas = medidas(con, tmp_path / "no existe")
    assert set(vistas) == set(LIMITES) - {"copia fuera"}  # sin ese servicio, no se vigila
    assert vistas["base de datos"].marca is None
    assert vistas["informes"].marca is None
    assert vistas["copia"].marca == "falta"
    assert {clave: m.depende for clave, m in vistas.items() if m.depende} == {
        "fotos": ("ingesta",),
        "reglas": ("ingesta",),
        "mercados": ("ingesta",),
        "informes": ("ingesta", "fotos"),
    }


def test_cada_marca_cambia_solo_con_lo_suyo(con: Conexion, tmp_path: Path) -> None:
    def marcas() -> dict[str, str | None]:
        return {clave: m.marca for clave, m in medidas(con, tmp_path).items()}

    foto(con, INICIO - timedelta(hours=2))
    pasos: list[tuple[str, Callable[[], None]]] = [
        ("fotos", lambda: foto(con, INICIO - timedelta(hours=1))),
        ("reglas", lambda: progreso.anotar(con, progreso.REGLAS, 7)),
        ("mercados", lambda: progreso.anotar(con, progreso.REVISION, 7)),
    ]
    for clave, avanzar in pasos:
        antes = marcas()
        avanzar()
        assert {c for c, marca in marcas().items() if marca != antes[c]} == {clave}


def test_la_ingesta_avanza_si_se_mueve_el_ultimo_evento_o_el_bloque_definitivo(
    con: Conexion, tmp_path: Path
) -> None:
    def marca() -> str | None:
        return medidas(con, tmp_path)["ingesta"].marca

    for p in ("morpho", "aave"):
        progreso.anotar(con, progreso.eventos(p), 100)
    vistas = [marca()]
    evento(con, 90, INICIO, definitivo=True)  # los definitivos no se miran: no hay índice
    assert marca() == vistas[-1]
    evento(con, 101, INICIO, definitivo=False)
    vistas.append(marca())
    evento(con, 105, INICIO, definitivo=False)
    vistas.append(marca())
    progreso.anotar(con, progreso.eventos("morpho"), 103)  # falta Aave
    assert marca() == vistas[-1]
    progreso.anotar(con, progreso.eventos("aave"), 103)
    vistas.append(marca())
    assert len(set(vistas)) == len(vistas)


def test_recuperando_fotos_no_se_piden_ni_mercados_ni_informes(
    con: Conexion, tmp_path: Path
) -> None:
    foto(con, INICIO - timedelta(hours=1))
    evento(con, 1, INICIO, definitivo=False)
    al_dia = leer(con, tmp_path, INICIO, INICIO)
    assert not any(m.pausa for m in al_dia.medidas)
    assert "por recuperar" not in " ".join(al_dia.resumen)
    tarde = leer(con, tmp_path, INICIO + timedelta(hours=1), INICIO)
    assert {m.clave for m in tarde.medidas if m.pausa} == {"mercados", "informes"}
    assert "Última foto: 27-12 a las 05:00, quedan 2 por recuperar" in tarde.resumen
    assert fotografiar.horas_pendientes(con, INICIO) == 1
    assert fotografiar.horas_pendientes(con, INICIO + timedelta(minutes=59)) == 1


def test_mientras_bajan_los_eventos_no_se_piden_fotos_ni_reglas(
    con: Conexion, tmp_path: Path
) -> None:
    """Tras un mes apagado son hora y media, sin provisionales o con los de antes de apagar."""

    def en_pausa(ahora: datetime) -> set[str]:
        return {c for c, m in medidas(con, tmp_path, ahora).items() if m.pausa}

    foto(con, INICIO)
    assert en_pausa(INICIO) == {"fotos", "reglas"}
    evento(con, 1, INICIO, definitivo=False)
    assert en_pausa(INICIO + timedelta(minutes=59)) == set()
    assert en_pausa(INICIO + timedelta(minutes=61)) >= {"fotos", "reglas"}


def test_los_informes_nuevos_y_los_que_faltan(con: Conexion, tmp_path: Path) -> None:
    foto(con, datetime(2026, 12, 24, tzinfo=UTC))
    for fecha, intento in (
        (date(2026, 12, 24), INICIO),  # ya avisado: el último intento que se vio
        (date(2026, 12, 25), INICIO + timedelta(hours=1)),
        (date(2026, 11, 2), INICIO + timedelta(hours=2)),  # hace más de un mes, repetido hoy
    ):
        con.execute(
            "INSERT INTO quality_reports (chain_id, day, result, tried_at)"
            " VALUES (%s, %s, 'failed', %s)",
            (BASE, fecha, intento),
        )
    lectura = leer(con, tmp_path, INICIO + timedelta(days=2), INICIO)
    assert [i.fecha.day for i in lectura.informes] == [25, 2]  # por orden de intento
    assert "Informe del 25-12: FALLO" in lectura.resumen
    [faltan] = [m for m in lectura.medidas if m.clave == "informes"]
    assert faltan.marca and faltan.mal.endswith(": 26-12, 27-12")


def test_la_copia_tiene_que_ser_la_de_hoy_en_utc(con: Conexion, tmp_path: Path) -> None:
    (tmp_path / "vigia_2026-12-26.dump").touch()
    (tmp_path / "copia.tmp").touch()
    assert medidas(con, tmp_path)["copia"].marca == "falta"
    (tmp_path / "vigia_2026-12-27.dump").touch()
    assert medidas(con, tmp_path)["copia"].marca is None
    # En España ya es 28, pero la copia lleva la fecha de UTC
    assert medidas(con, tmp_path, INICIO.replace(hour=23, minute=30))["copia"].marca is None
    assert medidas(con, tmp_path, INICIO + timedelta(hours=19))["copia"].marca == "falta"


def test_la_copia_de_fuera_tiene_que_ser_la_ultima(con: Conexion, tmp_path: Path) -> None:
    subida = tmp_path / "subida"

    def fuera() -> str | None:
        vistas = {m.clave: m for m in leer(con, tmp_path, INICIO, INICIO, subida).medidas}
        return vistas["copia fuera"].marca

    (tmp_path / "vigia_2026-12-26.dump").touch()
    subida.write_text("vigia_2026-12-26.dump\n", encoding="utf-8")
    assert fuera() is None  # la de hoy aún no se ha hecho: no hay nada que subir
    (tmp_path / "vigia_2026-12-27.dump").touch()
    pendiente = fuera()
    assert pendiente
    # Al día siguiente falta otra, pero la marca no cambia: si lo hiciera, no avisaría nunca
    (tmp_path / "vigia_2026-12-28.dump").touch()
    assert fuera() == pendiente
    subida.write_text("vigia_2026-12-28.dump\n", encoding="utf-8")
    assert fuera() is None
