# ADR-002 · Ingesta en directo, esquema y mercados de fiar

- **Estado:** aceptado
- **Fecha:** 2026-12-09
- **Modifica:** los puntos 3 (tiempo real) y 6 (interfaz común) del [ADR-001](0001-arquitectura-inicial.md)
- **Modificado después:** el punto 1 lo cambia el [ADR-003](0003-eventos-con-eth-getlogs.md)

## Contexto

El ADR-001 se escribió antes de tener datos. Con los 67 millones de eventos de Morpho Blue y Aave V3 ya cargados, varias ideas han resultado caras o innecesarias:

- Recibir los eventos por websocket desde Alchemy obliga a mantener la conexión abierta y a detectar y rellenar los huecos de cada corte. Vigía predice a 24 y 72 horas: no necesita reaccionar en segundos.
- Calcular las posiciones de Morpho sumando todos los eventos tarda casi dos minutos cada vez.
- El esquema se creaba con scripts que Docker solo ejecuta con la base de datos vacía, así que no había forma de cambiarlo después.
- Cualquiera puede crear un mercado en Morpho. Sumados sin mirar, deben 150.000 millones de dólares; de verdad son unos 1.300.

## Decisión

1. **Los eventos nuevos se piden a HyperSync cada minuto**, con la misma consulta que el histórico. Alchemy queda para leer estado y para saber cuál es el último bloque definitivo.
2. **Los eventos recientes son provisionales.** Base tarda entre 15 y 20 minutos en dar un bloque por definitivo. Hasta entonces, cada vuelta borra los eventos provisionales y los vuelve a guardar. Así una reorganización se corrige sola, sin código especial.
3. **La tabla `progress` dice hasta qué bloque ha llegado cada proceso.** Se escribe en la misma transacción que los datos: si algo se corta, se sigue desde ahí sin huecos ni repeticiones.
4. **Los saldos de Morpho se guardan ya sumados** (`morpho.position_state` y `morpho.market_state`), solo con bloques definitivos. Se pueden borrar y volver a calcular. Desde T05 se hace lo mismo con los de Aave (`aave.position_state`) y con sus garantías y e-Mode (`aave.collateral_state` y `aave.emode_state`), que avanzan a la vez.
5. **El esquema cambia con migraciones numeradas** (`db/migrations`), que se aplican una sola vez. Las vistas se recrean cada vez.
6. **Las lecturas de contratos se agrupan con Multicall3** y, si Alchemy no contesta, se repiten en un nodo público.
7. **Cada protocolo se describe en `vigia.indexer.protocolos`**: sus eventos, cuáles descargar y qué vistas los traducen. El cálculo de posiciones es distinto en cada uno y no se fuerza a una interfaz común.
8. **Cada mercado de Morpho tiene un estado** (`markets.status`). Solo se suman dólares de los que están en `ok`: tokens normales, con precio fiable y con más garantía que deuda.

## Alternativas descartadas

| Alternativa | Por qué no |
|---|---|
| Websocket de Alchemy (`eth_subscribe`) | Más código para cortes y huecos, a cambio de unos segundos que no hacen falta |
| Guardar solo bloques definitivos | Más simple, pero los datos irían siempre con 20 minutos de retraso |
| Leer todas las posiciones del contrato en cada foto | 77.000 lecturas por foto; sumar eventos no cuesta nada y se comprueba con el total de cada mercado |
| Alembic para las migraciones | Está pensado para SQLAlchemy, que no usamos; 100 líneas de código propio bastan |
| Lista de mercados buenos hecha a mano | Se queda vieja y excluye los nuevos sin avisar |

## Consecuencias

- **A favor:** un corte de horas o días se recupera solo; una foto de Morpho tarda 6 segundos; el histórico y el directo se comprueban entre sí, porque cargan los mismos eventos por caminos distintos.
- **En contra:** los datos llegan con hasta un minuto de retraso; dependemos más de HyperSync; el estado de los mercados depende de los precios de DefiLlama y solo vale para el presente. Para estudiar el pasado hay que usar los precios de entonces.
