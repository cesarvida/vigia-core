-- Esquema inicial de Vigía (plan, Anexo B).
-- Solo se ejecuta la primera vez que arranca el contenedor con el volumen vacío.

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE markets (
  protocol text NOT NULL, market_id text NOT NULL, loan_token text, collateral_token text,
  oracle text, irm text, lltv numeric, lif numeric, created_block bigint,
  PRIMARY KEY (protocol, market_id));

-- Hashes y direcciones en binario (bytea): ocupan la mitad que en texto hexadecimal.
CREATE TABLE events_raw (
  block bigint NOT NULL, ts timestamptz NOT NULL, log_index int NOT NULL,
  finalized boolean NOT NULL DEFAULT false, tx_hash bytea NOT NULL, address bytea NOT NULL,
  topic0 bytea NOT NULL, topic1 bytea, topic2 bytea, topic3 bytea, data bytea,
  PRIMARY KEY (tx_hash, log_index));
CREATE INDEX ON events_raw (topic0, block);

-- Archivos Parquet ya cargados en events_raw: permite reanudar la carga.
CREATE TABLE ingest_files (
  source text NOT NULL, file text NOT NULL, rows int NOT NULL, inserted int NOT NULL,
  loaded_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source, file));

CREATE TABLE liquidations (
  tx_hash text, log_index int, ts timestamptz NOT NULL, protocol text, market_id text,
  borrower text, liquidator text, repaid numeric, seized numeric, bad_debt numeric,
  repaid_usd double precision, seized_usd double precision, bad_debt_usd double precision,
  PRIMARY KEY (tx_hash, log_index));

CREATE TABLE positions_snapshot (
  ts timestamptz NOT NULL, protocol text NOT NULL, market_id text NOT NULL, address text NOT NULL,
  collateral numeric, debt numeric, collateral_usd double precision, debt_usd double precision,
  hf double precision, lltv double precision, source text,
  PRIMARY KEY (ts, protocol, market_id, address));
SELECT create_hypertable('positions_snapshot', 'ts', chunk_time_interval => interval '7 days');
ALTER TABLE positions_snapshot SET (timescaledb.compress,
  timescaledb.compress_segmentby = 'protocol, market_id');
SELECT add_compression_policy('positions_snapshot', interval '14 days');

CREATE TABLE prices (asset text, ts timestamptz, price double precision, source text,
  PRIMARY KEY (asset, ts, source));
SELECT create_hypertable('prices', 'ts');

CREATE TABLE predictions (
  ts timestamptz NOT NULL, model_version text, protocol text, market_id text, address text,
  p24 real, p72 real, shap_top3 jsonb,
  PRIMARY KEY (ts, model_version, protocol, market_id, address));
SELECT create_hypertable('predictions', 'ts');

CREATE SCHEMA app;     -- datos personales: acceso restringido
CREATE TABLE app.users (id bigserial PRIMARY KEY, email text UNIQUE, telegram_id bigint UNIQUE,
  plan text DEFAULT 'free', created_at timestamptz DEFAULT now());
CREATE TABLE app.watchlist (user_id bigint REFERENCES app.users, address text,
  threshold_p24 real DEFAULT 0.10, PRIMARY KEY (user_id, address));
CREATE TABLE app.api_keys (key_hash text PRIMARY KEY, user_id bigint REFERENCES app.users,
  plan text, created_at timestamptz DEFAULT now(), revoked boolean DEFAULT false);
CREATE TABLE app.alerts_sent (id bigserial PRIMARY KEY, user_id bigint, address text,
  ts timestamptz, p24 real, channel text);
