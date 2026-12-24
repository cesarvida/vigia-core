# ADR-003 · Eventos nuevos con `eth_getLogs`

- **Estado:** aceptado
- **Fecha:** 2026-12-24
- **Modifica:** el punto 1 del [ADR-002](0002-ingesta-y-esquema.md)

## Contexto

La ingesta pedía los eventos nuevos a Envio HyperSync. Desde diciembre de 2026 sus tokens gratuitos duran 14 días, con 5 por organización como mucho, y el primer plan de pago cuesta 70 $ al mes. El nuestro caducó el 22 de diciembre y el proyecto, de momento, no paga servicios.

`eth_getLogs` es la llamada estándar de cualquier nodo para pedir eventos. El plan gratuito de Alchemy solo admite 10 bloques por consulta: seguir a Base costaría unos 78 millones de CU al mes, y el plan da 30. Dos nodos públicos, sin cuenta ni clave, admiten tramos útiles. Límites medidos el 23 de diciembre:

| Nodo | Contratos por consulta | Bloques por consulta | Eventos por respuesta |
|---|---|---|---|
| PublicNode | 10 | 50.000 | 20.000 |
| Tenderly | no medido | 10.000 | 20.000 |

Los dos dan la hora de cada bloque (`blockTimestamp`) y dan error, sin contestar a medias, si se piden bloques que aún no tienen.

## Decisión

1. **Los eventos nuevos se piden con `eth_getLogs` a PublicNode, con Tenderly de reserva** (`vigia.indexer.getlogs`). HyperSync queda solo para descargar el histórico.
2. **Se piden tramos de 2.000 bloques.** Si uno trae demasiados eventos, se parte en dos hasta que quepa.
3. **Se pasa al nodo de reserva** si el primero no contesta, si no llega ni al último bloque definitivo o si manda algo que no se entiende.
4. **Lo definitivo se guarda tramo a tramo y lo provisional, en una sola transacción.** Así, un corte no repite lo ya guardado y la parte reciente nunca queda a medias.
5. **La tabla no cambia:** `eth_getLogs` se convierte al mismo formato que la descarga masiva.

## Alternativas descartadas

| Alternativa | Por qué no |
|---|---|
| Pagar HyperSync (70 $ al mes) | Hay una forma gratuita que da los mismos datos |
| Renovar el token gratuito cada 14 días | Hay 5 como mucho: se acaban en diez semanas |
| `eth_getLogs` de Alchemy | 10 bloques por consulta en el plan gratuito |
| SQD Portal | El acceso gratuito es para desarrollo y se satura con tramos grandes |

## Comprobación

En 20.000 bloques (del 72.036.671 al 72.056.670), PublicNode y Tenderly dan los mismos 4.810 eventos que HyperSync dejó en la base de datos, iguales en las 10 columnas.

El 24 de diciembre la ingesta recuperó así 2.345.147 bloques de Base (5,4 días): 588.539 eventos en 922 s. Después, las posiciones reconstruidas coincidieron con los contratos y unas muestras del tramo, con 5.745 eventos, fueron idénticas en Tenderly.

## Consecuencias

- **A favor:** la ingesta no necesita cuenta ni clave para los eventos, y el código es síncrono y más simple.
- **En contra:**
  - Son nodos públicos sin garantías, y sus límites pueden cambiar sin aviso.
  - Un nodo con un retraso de pocos minutos borra lo más reciente hasta la vuelta siguiente.
  - El rango solo se parte con los mensajes de error conocidos. Con otro distinto, la ingesta repetiría el mismo tramo.
  - Volver a descargar todo el histórico sigue necesitando un token de HyperSync.
- **Pendiente:** comparar cada día lo guardado con la otra fuente, para detectar eventos que falten.
