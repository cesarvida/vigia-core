-- Ingesta en directo: los eventos de los últimos minutos son provisionales (finalized = false) y en
-- cada vuelta se borran y se vuelven a descargar. Este índice solo contiene esos: es diminuto.
CREATE INDEX events_raw_provisional ON events_raw (block) WHERE NOT finalized;

-- Hasta qué bloque están completos los eventos ya cargados, según el nombre de sus archivos
-- (eventos_<primer bloque>_<último bloque>.parquet).
INSERT INTO progress (chain_id, process, block)
SELECT chain_id, 'eventos.' || source, max(substring(file FROM '_(\d+)\.parquet$')::bigint)
FROM ingest_files GROUP BY chain_id, source;
