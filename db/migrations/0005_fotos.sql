-- Fotos de las posiciones y predicciones, con un diseño más pequeño. Las tablas estaban vacías.
--
-- Cada posición se describe una sola vez, en positions, y las fotos la citan por su número: 4 bytes
-- en lugar de los 120 de protocolo, mercado y dirección. Medido con 30.000 posiciones y fotos cada
-- hora: una semana ocupa 551 MB sin comprimir (antes, 2.060) y 94 MB comprimida (antes, 171).

CREATE TABLE positions (
  id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  chain_id int NOT NULL DEFAULT 8453, protocol text NOT NULL, market_id text NOT NULL,
  address text NOT NULL,
  UNIQUE (chain_id, protocol, market_id, address));
COMMENT ON COLUMN positions.market_id IS
  'Morpho: el mercado. Aave: el Pool, porque allí cada cuenta es una sola posición';

DROP TABLE positions_snapshot;
CREATE TABLE positions_snapshot (
  ts timestamptz NOT NULL, position_id int NOT NULL REFERENCES positions,
  collateral double precision, debt double precision,
  collateral_usd real, debt_usd real, hf real,
  PRIMARY KEY (position_id, ts));
COMMENT ON COLUMN positions_snapshot.collateral IS
  'En unidades del token, ya con sus decimales. En Aave, vacío: una cuenta mezcla varios tokens';
SELECT create_hypertable('positions_snapshot', by_range('ts', interval '7 days'));
ALTER TABLE positions_snapshot SET (timescaledb.enable_columnstore,
  timescaledb.segmentby = 'position_id', timescaledb.orderby = 'ts');
CALL add_columnstore_policy('positions_snapshot', after => interval '7 days');

DROP TABLE predictions;
CREATE TABLE predictions (
  ts timestamptz NOT NULL, position_id int NOT NULL REFERENCES positions,
  model_version text NOT NULL, p24 real, p72 real, shap_top3 jsonb,
  PRIMARY KEY (position_id, ts, model_version));
SELECT create_hypertable('predictions', by_range('ts', interval '7 days'));
