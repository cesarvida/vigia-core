# ADR-005 · Un informe de calidad por día de la cadena, en un servicio aparte

- **Estado:** aceptado
- **Fecha:** 2026-12-25
- **Complementa:** el [ADR-004](0004-recuperar-las-fotos-perdidas.md)

## Contexto

Los controles de calidad (`vigia.calidad`) comparan un día entero con los contratos y con otros nodos. Hasta ahora se lanzaban a mano y el resultado solo salía por pantalla. Tienen que hacerse solos, quedar guardados y no exigir un equipo siempre encendido.

Además, un control puede no aprobarse por dos motivos muy distintos: que nuestros datos estén mal, o que un servicio de fuera no haya contestado.

## Decisión

1. **Manda qué días no tienen informe, no la hora.** Un día se revisa cuando ya está la primera foto del siguiente: como las fotos se hacen por orden, las suyas están todas y sus eventos son definitivos. Al volver de un parón se hacen, por orden, los que falten.
2. **Cada informe se guarda** en `quality_reports` (uno por día) y `quality_checks` (uno por control), con sus fallos, sus avisos y lo que se ha quedado sin mirar.
3. **Tres resultados:** `ok`, `failed` (algún dato está mal: no se repite solo, porque volvería a salir lo mismo) e `incomplete` (algo no se ha podido mirar: se repite a la hora, a las 2, 4, 8 y 16 horas y después cada día, hasta 10 veces en total). Un día incompleto no frena a los demás.
4. **En un contenedor aparte,** con su propio nombre de imagen: cambiar los controles no obliga a volver a crear la ingesta.
5. **La ingesta va primero:** mientras recupera fotos no se hace ningún informe, porque los dos gastan del mismo nodo.

## Alternativas descartadas

| Alternativa | Por qué no |
|---|---|
| Una tarea programada a una hora fija (cron) | Con el equipo apagado a esa hora, ese día se pierde |
| Hacerlo dentro de la ingesta | Tarda de 1 a 3 minutos, y mientras tanto no entrarían eventos. Un error en un control podría pararla |
| Guardar los informes en archivos | No se pueden consultar con SQL ni entran en la copia de seguridad |
| Contar como fallo que un servicio no conteste | Un día bueno saldría como malo por una caída ajena |

## Consecuencias

- **A favor:** el equipo se puede apagar sin perder ningún informe, y queda un historial que se puede consultar y enseñar.
- **En contra:**
  - Cada informe gasta unas 12.000 unidades de Alchemy, la cuarta parte que un día de ingesta. Los reintentos tienen un tope de 10: sin él, con un servicio caído un mes se repetirían 30 días cada día. Pasado el tope hay que pedirlo a mano, y Docker marca el servicio como `unhealthy`.
  - Un `failed` que en realidad fuera pasajero se queda así hasta que alguien lo repite a mano.
