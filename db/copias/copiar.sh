#!/bin/sh
# Copia de seguridad de la base de datos en /copias.
# Uso: copiar.sh (una copia) o copiar.sh diaria (una al día, sin parar nunca)
#
# No incluye los eventos (29 GB) ni lo que sale de ellos, ni los precios: se vuelve a descargar y a
# calcular. Los precios se guardan en trozos de 7 días, que son tablas aparte: de ahí «and-children».
# Se guardan las 14 últimas copias, una por día.
set -eu
cd "${DIR_COPIAS:-/copias}" # otra carpeta solo la usan los tests

copiar() {
  archivo="vigia_$(date +%F).dump" # el día en que empieza, aunque acabe pasada la medianoche
  pg_dump --format=custom --file=copia.tmp \
    --exclude-table-data=public.events_raw \
    --exclude-table-data=public.ingest_files \
    --exclude-table-data=public.progress \
    --exclude-table-data=morpho.position_state \
    --exclude-table-data=morpho.market_state \
    --exclude-table-data=aave.position_state \
    --exclude-table-data=aave.collateral_state \
    --exclude-table-data=aave.emode_state \
    --exclude-table-data-and-children=public.prices &&
    pg_restore --list copia.tmp >/dev/null && # ¿se puede leer?
    mv copia.tmp "$archivo" &&
    # Si no se puede borrar una antigua, la de hoy está hecha igual
    { ls vigia_*.dump | sort -r | tail -n +15 | xargs -r rm -- ||
      echo "$(date +%FT%T) No se han podido borrar las copias antiguas" >&2; }
}

if [ "${1:-}" != diaria ]; then
  copiar
  exit
fi
# Se mira cada 10 minutos si ya está la de hoy, en vez de dormir un día entero: el rato que el
# equipo pasa suspendido no cuenta para sleep, y se saltaban días.
while true; do
  if [ ! -f "vigia_$(date +%F).dump" ]; then
    # Al reiniciar Docker, todo arranca a la vez: sin esperar, la primera copia fallaría.
    until pg_isready --quiet; do sleep 5; done
    if copiar; then
      echo "$(date +%FT%T) Copia hecha"
    else
      echo "$(date +%FT%T) LA COPIA HA FALLADO: se volverá a intentar en una hora" >&2
      sleep 3000 # con los 600 de abajo, una hora
    fi
  fi
  sleep 600
done
