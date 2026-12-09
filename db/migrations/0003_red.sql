-- Red (chain id) de cada dato: 8453 es Base. Deja la base de datos lista para otras redes sin tener
-- que reescribirla entonces. Añadir la columna es instantáneo aunque la tabla tenga millones de
-- filas: PostgreSQL apunta el valor por defecto una sola vez y no las toca.

-- La clave de events_raw no cambia: el hash de una transacción ya incluye la red en que se firmó.
ALTER TABLE events_raw ADD COLUMN chain_id int NOT NULL DEFAULT 8453;

ALTER TABLE markets ADD COLUMN chain_id int NOT NULL DEFAULT 8453,
  DROP CONSTRAINT markets_pkey, ADD PRIMARY KEY (chain_id, protocol, market_id);
ALTER TABLE ingest_files ADD COLUMN chain_id int NOT NULL DEFAULT 8453,
  DROP CONSTRAINT ingest_files_pkey, ADD PRIMARY KEY (chain_id, source, file);
ALTER TABLE liquidations ADD COLUMN chain_id int NOT NULL DEFAULT 8453,
  DROP CONSTRAINT liquidations_pkey, ADD PRIMARY KEY (chain_id, tx_hash, log_index);
ALTER TABLE prices ADD COLUMN chain_id int NOT NULL DEFAULT 8453,
  DROP CONSTRAINT prices_pkey, ADD PRIMARY KEY (chain_id, asset, source, ts);
ALTER TABLE aave.reserves ADD COLUMN chain_id int NOT NULL DEFAULT 8453,
  DROP CONSTRAINT reserves_pkey, ADD PRIMARY KEY (chain_id, asset, block);
ALTER TABLE aave.emodes ADD COLUMN chain_id int NOT NULL DEFAULT 8453,
  DROP CONSTRAINT emodes_pkey, ADD PRIMARY KEY (chain_id, category, block);
