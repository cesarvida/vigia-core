# ADR-006 · Avisos al operador que cuentan solo el tiempo despierto

- **Estado:** aceptado
- **Fecha:** 2026-12-27 (cambiado el 2026-12-30: los cortes de Internet)
- **Complementa:** el [ADR-004](0004-recuperar-las-fotos-perdidas.md) y el [ADR-005](0005-informes-de-calidad-diarios.md)

## Contexto

Hay que saber por Telegram si algo se para: la ingesta, las fotos, los informes, la copia o la base de datos. Pero el equipo es un portátil que se apaga y se suspende a menudo, y al volver todo se recupera solo (ADR-004). `scripts/estado.py` mira cuánto hace, en hora real, que cada proceso no avanza: tras una noche suspendido dice «PARADO» hasta la primera vuelta. Con esa regla llegarían avisos falsos a diario, y un aviso que suele ser falso se deja de leer.

## Decisión

Un programa propio, `scripts/avisos.py`, que mira una vez por minuto y cuenta cuánto lleva cada cosa sin avanzar **con el equipo despierto**:

- **El tiempo sale del reloj monótono.** En Docker Desktop se para al suspender el equipo. Medido el 26-dic-2026: en 53 horas le faltaban 76.398 segundos, y las suspensiones que apunta Windows suman 76.418. En ninguna vuelta se cuentan más de 2 minutos: así tampoco importa si el reloj no se para, como pasa en Windows fuera de Docker.
- **Las cuentas se guardan en un archivo.** Así siguen aunque el equipo se encienda media hora al día, y aunque lo que se caiga sea la base de datos.
- **10 minutos de margen** al encender y al despertar.
- **El tiempo sin Internet tampoco cuenta** para lo que lo necesita: todo menos la base de datos y la copia local. Para enterarse de los cortes pregunta a Telegram si contesta en cada vuelta, no solo cuando tiene algo que decir, y los apunta en el log. Hasta el 30-dic-2026, cada reconexión abría otros 10 minutos sin avisos: con cortes más seguidos que eso no salía ninguno, aunque hubiera una avería.
- **La ingesta avanza si cambia el último evento provisional o el bloque definitivo.** El definitivo solo no sirve: con todo bien se queda quieto hasta 10 minutos.
- **Un mensaje al empezar y otro al arreglarse.** Si se para la base de datos o la ingesta, lo que depende de ellas deja de contar. Tampoco se piden fotos mientras la ingesta baja los eventos de un parón de semanas.
- **Un resumen al día**, que además vigila al vigilante: si un día con el equipo encendido no llega, algo pasa. Al encender y tras un corte espera a que la ingesta avance, o a que salga su aviso: así no dice «funciona» sin saberlo.

## Alternativas

- **Grafana Alerting.** Habría que explicarle lo mismo (suspensiones, márgenes, dependencias) con consultas SQL, más difícil de probar. Grafana se usa para mirar, no para avisar.
- **python-telegram-bot.** La versión 22.8 pide una versión de httpx anterior a la nuestra. Para enviar un texto basta una petición. Volverá a valorarse para el bot de los usuarios.
- **Un vigilante externo, como Healthchecks.io.** No distingue un equipo apagado de una avería. Tendrá sentido cuando Vigía esté en un servidor.

## Consecuencias

- Se ha probado con un simulador que mezcla al azar apagados, suspensiones, averías y cortes de Internet, sueltos y en rachas. En 3.000 días simulados con 41.000 cortes no hubo ningún aviso falso ni se quedó ninguna avería sin avisar. El aviso más tardío salió 9 minutos después de su límite, contando solo los minutos con Internet: es el margen al encender. Con la regla anterior, en los mismos días, 2 avisos falsos, 2 averías sin avisar y hasta 83 minutos de retraso.
- La ingesta avisa a los 15 minutos, y no antes, porque espera hasta 5 minutos y medio si el servicio de precios se queda colgado durante una foto. Con un límite de 5 minutos salían avisos que se arreglaban solos.
- Los cortes no suman tiempo, pero si la ingesta ya llevaba más de 11 minutos parada antes de uno, los que tarda en ponerse al día pueden completar los 15 y dar un aviso que se arregla solo.
- Si solo falla Telegram, cuenta como un corte aunque haya Internet: al volver, el aviso de una avería puede tardar su límite entero (12 horas en la copia de fuera) y decir menos tiempo del real.
- Si Telegram entrega un mensaje pero su respuesta se pierde, el mensaje se repite: es mejor que perderlo.
- Con el equipo recién encendido, una avería tarda unos 10 minutos en avisarse. Si falla a ratos, «arreglado» no llega hasta que pasa 20 minutos bien.
- Si Docker no arranca, no sale ningún mensaje: solo se nota porque falta el resumen.
- Con el equipo apagado no se vigila nada. Tampoco hay nada en marcha que vigilar.
- En un servidor que no se suspende funciona igual: los dos relojes corren a la vez.
