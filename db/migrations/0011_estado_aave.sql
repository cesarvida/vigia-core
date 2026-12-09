-- Saldos de Aave V3 ya sumados hasta un bloque, para no sumar todos los eventos cada vez.
-- Se pueden borrar y volver a calcular (src/vigia/indexer/aave_posiciones.py).

-- Por usuario y activo, escalados: lo depositado en aTokens y la deuda. Solo posiciones abiertas.
CREATE TABLE aave.position_state (
  chain_id int NOT NULL DEFAULT 8453, reserve bytea NOT NULL, address bytea NOT NULL,
  scaled_balance numeric NOT NULL, scaled_debt numeric NOT NULL,
  PRIMARY KEY (chain_id, reserve, address));
