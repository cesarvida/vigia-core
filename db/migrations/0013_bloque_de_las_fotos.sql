-- Cada foto apunta el bloque en el que se leyó: con él se puede comprobar contra la cadena.
-- En dos pasos porque TimescaleDB no deja añadir de golpe una columna NOT NULL sin valor por
-- defecto a una tabla comprimida por columnas. La tabla está vacía: nada puede incumplirlo.
ALTER TABLE positions_snapshot ADD COLUMN block bigint;
ALTER TABLE positions_snapshot ALTER COLUMN block SET NOT NULL;
COMMENT ON COLUMN positions_snapshot.block IS
  'Bloque definitivo de la posición, de los precios de los oráculos y de ts';
