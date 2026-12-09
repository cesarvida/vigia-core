-- La ingesta borra y vuelve a guardar los eventos provisionales cada minuto: más de un millón de
-- filas al día. PostgreSQL recupera ese espacio cuando lo borrado llega al 20 % de la tabla; aquí
-- serían 13 millones de filas y varios GB. Con el 2 %, lo recupera cada día.
ALTER TABLE events_raw SET (autovacuum_vacuum_scale_factor = 0.02);
