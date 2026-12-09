-- Saldos de Morpho Blue ya sumados hasta un bloque, para no sumar todos los eventos cada vez.
-- Se pueden borrar y volver a calcular en un minuto (src/vigia/indexer/morpho_posiciones.py).

-- Hasta qué bloque ha llegado cada proceso.
CREATE TABLE progress (
  chain_id int NOT NULL DEFAULT 8453, process text NOT NULL, block bigint NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (chain_id, process));

-- Por usuario y mercado. Solo posiciones abiertas: con deuda o con garantía.
CREATE TABLE morpho.position_state (
  chain_id int NOT NULL DEFAULT 8453, id bytea NOT NULL, address bytea NOT NULL,
  borrow_shares numeric NOT NULL, collateral numeric NOT NULL,
  PRIMARY KEY (chain_id, id, address));

-- Por mercado: deuda total, en activos y en participaciones.
CREATE TABLE morpho.market_state (
  chain_id int NOT NULL DEFAULT 8453, id bytea NOT NULL,
  borrow_assets numeric NOT NULL, borrow_shares numeric NOT NULL,
  PRIMARY KEY (chain_id, id));
