#!/bin/sh
# Recupera una copia de seguridad en una base de datos nueva (nunca encima de otra).
# Uso: restaurar.sh <archivo de /copias> <nombre de la base de datos nueva>
set -eu
copia="/copias/$1"
nueva="$2"
[ -f "$copia" ]

createdb "$nueva"
# Los usuarios no van en la copia: en un servidor nuevo hay que crear el de lectura.
psql -Xq -d "$nueva" -c "CREATE ROLE vigia_lectura NOLOGIN" 2>/dev/null || true
psql -Xq -v ON_ERROR_STOP=1 -d "$nueva" -c "CREATE EXTENSION timescaledb" 2>/dev/null
psql -Xqt -v ON_ERROR_STOP=1 -d "$nueva" -c "SELECT timescaledb_pre_restore()"
pg_restore --exit-on-error --dbname="$nueva" "$copia"
psql -Xqt -v ON_ERROR_STOP=1 -d "$nueva" -c "SELECT timescaledb_post_restore()"
echo "Copia recuperada en $nueva"
