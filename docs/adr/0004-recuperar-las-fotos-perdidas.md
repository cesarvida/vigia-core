# ADR-004 · Recuperar las fotos de las horas en que la ingesta estuvo parada

- **Estado:** aceptado
- **Fecha:** 2026-12-25
- **Complementa:** el [ADR-003](0003-eventos-con-eth-getlogs.md)

## Contexto

La ingesta corre en un equipo que no tiene por qué estar siempre encendido. Los eventos ya se recuperaban solos, porque `eth_getLogs` sirve para bloques pasados. Las fotos del factor de salud, no: se hacían solo de la hora en curso, así que cada hora apagado era una hora sin foto, y con esas fotos se entrenará el modelo.

Una foto junta los saldos, que salen de los eventos y se pueden sumar hasta cualquier bloque, con lecturas de los contratos en ese bloque (precios de los oráculos, totales de cada mercado y reglas de Aave) y con precios en dólares de DefiLlama a esa hora. Todo se puede pedir después, si el nodo guarda el estado antiguo.

## Decisión

1. **Las fotos se hacen por orden:** la siguiente a la última guardada, del primer bloque de su hora (se busca por bisección en la hora de los bloques).
2. **Los saldos sumados no pasan de ese bloque** hasta que la foto está hecha: así ve las posiciones de entonces.
3. **Una hora que falla no se salta:** se reintenta a los 5, 10, 20, 40 y 60 minutos, y los saldos esperan. Desde el octavo fallo seguido se apunta como error.
4. **Mientras recupera,** la ingesta hace una foto por vuelta sin descansar entre ellas, y no revisa qué mercados son de fiar: la revisión usaría datos de hoy para fotos de ayer.

## Alternativas descartadas

| Alternativa | Por qué no |
|---|---|
| Tener un equipo siempre encendido | Cuesta dinero o depende de que nadie lo apague. Hará falta cuando haya un servicio público, no antes |
| Saltarse las horas perdidas | El modelo aprendería de una historia con agujeros, justo en los ratos que nadie vigilaba |
| Rellenarlas copiando o interpolando otra foto | Serían datos que no han existido |

## Comprobación

El 25 de diciembre, con la cadena de verdad y sin guardar nada:

- El primer bloque de las 02:00 UTC de diez días atrás se encuentra con 24 peticiones en 3,8 s, y Alchemy da las reglas de Aave en ese bloque.
- Todas las lecturas de una foto del bloque de las 02:00 UTC del día anterior (contratos y precios en dólares de entonces) salen en 9 s: 68.199 posiciones de Morpho y 60.877 de Aave.

## Consecuencias

- **A favor:** el equipo se puede apagar sin perder datos. Cada foto tarda de 15 a 20 s, así que un día parado se recupera en unos 10 minutos.
- **En contra:**
  - Para las horas pasadas hace falta un nodo con el estado antiguo (Alchemy). Los nodos públicos que usa la ingesta no lo guardan.
  - Un mercado de Morpho creado durante el parón no entra en las fotos recuperadas.
  - Las reglas de Aave que hayan cambiado dos veces durante el parón no quedan todas apuntadas en `aave.reserves`. Las fotos sí usan las de su bloque.
