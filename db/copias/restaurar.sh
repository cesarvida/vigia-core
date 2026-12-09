#!/bin/sh
# Recupera una copia de seguridad en una base de datos nueva (nunca encima de otra).
# Uso: restaurar.sh <archivo de /copias> <nombre de la base de datos nueva>
set -eu
copia="/copias/$1"
nueva="$2"
[ -f "$copia" ] || {
  echo "No existe $copia" >&2
  exit 1
}
export PGOPTIONS="-c client_min_messages=error" # sin los avisos de bienvenida de TimescaleDB

createdb "$nueva"
# Los usuarios no van en la copia: en un servidor nuevo hay que crear el de lectura.
psql -Xq -d "$nueva" -c "CREATE ROLE vigia_lectura NOLOGIN" 2>/dev/null || true
# En una instalación nueva ya viene puesta (está en la plantilla de la que salen las demás).
psql -Xq -v ON_ERROR_STOP=1 -d "$nueva" -c "CREATE EXTENSION IF NOT EXISTS timescaledb"
psql -Xqt -v ON_ERROR_STOP=1 -d "$nueva" -c "SELECT timescaledb_pre_restore()"
pg_restore --exit-on-error --dbname="$nueva" "$copia"
psql -Xqt -v ON_ERROR_STOP=1 -d "$nueva" -c "SELECT timescaledb_post_restore()"
echo "Copia recuperada en $nueva"
