# ADR-007 · Copias cifradas fuera del ordenador, con restic

- **Estado:** aceptado
- **Fecha:** 2026-12-29
- **Complementa:** el [ADR-006](0006-avisos-al-operador.md)

## Contexto

La copia diaria (`db/copias/copiar.sh`) se queda en el mismo disco que la base de datos: si el disco se rompe o roban el equipo, se pierden las dos. Los eventos se pueden volver a descargar; las fotos del factor de salud, en la práctica, no: rehacer meses de fotos pide un nodo con todo el estado antiguo y muchas peticiones. Cada copia lleva todas las fotos, así que crece unos 30 MB por día y subirla entera cada vez no es viable.

## Decisión

Un servicio aparte, `nube`, que sube la última copia con [restic](https://restic.net) a un almacén compatible con S3 (Backblaze B2, con 10 GB gratis):

- **Se cifra antes de salir.** Quien guarda las copias no puede leerlas. A cambio, sin `RESTIC_PASSWORD` no hay forma de abrirlas: tiene que estar guardada también fuera del equipo.
- **Se suben los volcados tal cual, ya comprimidos.** restic parte cada archivo en trozos y solo envía los que faltan. Medido con las copias del 24 al 28-dic-2026: 223 MB de volcados ocupan 122 MB. Subirlos sin comprimir para que restic reconozca más trozos ocuparía 110 MB, pero pide otro volcado al día.
- **Se guardan 14 diarias, 8 semanales y 12 mensuales**, con la hora de la copia y no la de la subida. Se agrupan por equipo: por defecto restic agrupa por ruta y, como el nombre cambia cada día, no borraría ninguna.
- **Antes de borrar las antiguas se comprueba el almacén** (`restic check`).
- **El almacén solo se crea la primera vez.** Si ya se había subido algo y no aparece, es un error: crear otro vacío escondería que se han perdido las copias.
- **Los avisos lo vigilan.** El servicio apunta en un archivo la última copia subida. Si pasan 12 horas con el equipo encendido sin que salga la última, llega un aviso.

## Alternativas

- **Google Drive.** Con el conector que usábamos, cada archivo no puede pasar de unos 7 MB y hay que partir las copias a mano.
- **La API propia de B2.** restic recomienda la compatible con S3, porque su biblioteca de B2 gestiona peor los errores.
- **Subir desde `copiar.sh`.** Un solo servicio, pero la copia local pasaría a depender de Internet, y sus claves estarían en el contenedor que entra en la base de datos.

## Consecuencias

- El contenedor `nube` solo puede leer `data/copias` y no recibe ninguna clave de la base de datos.
- La clave de B2 puede borrar, porque hace falta para quitar las copias antiguas. Quien entre en el equipo podría borrar también las de fuera.
- Un apagón a mitad de subida deja un bloqueo en el almacén. Para saber si su dueño sigue vivo, restic manda SIGHUP al proceso que tenga ahora ese número, y en un contenedor puede ser el propio guion. Por eso lo ignora. En ese caso lo reintenta hasta que el bloqueo caduca, a los 30 minutos.
- Si nunca se ha llegado a subir ninguna, los avisos no dicen nada: hay que mirar el log la primera vez.
- Los 10 GB gratis darán para unos 11 meses, si las fotos siguen ocupando unos 30 MB al día. Cada copia las lleva todas, así que borrar las antiguas casi no libera sitio.
- Si se rehace a mano la copia de un día, el servicio no se entera, porque el nombre no cambia: hay que ejecutar `subir.sh` una vez.
- `restic check` no vuelve a bajar los datos. La prueba de que una copia sirve es recuperarla: `scripts/recuperar_copia.sh` lo hace en una base de datos nueva, y la CI lo ejecuta en cada cambio con un almacén de prueba.
