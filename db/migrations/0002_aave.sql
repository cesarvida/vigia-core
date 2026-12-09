-- Reglas de riesgo de Aave V3. Cada fila vale desde su bloque hasta la siguiente del mismo activo
-- o categoría. Porcentajes en puntos básicos: 8300 = 83 %; un bonus de 10500 es un 5 % de premio.
CREATE SCHEMA IF NOT EXISTS aave;

CREATE TABLE IF NOT EXISTS aave.reserves (
  asset text NOT NULL, block bigint NOT NULL, ts timestamptz NOT NULL,
  reserve_id int NOT NULL, symbol text NOT NULL, a_token text NOT NULL, debt_token text NOT NULL,
  decimals int NOT NULL, ltv int NOT NULL, liquidation_threshold int NOT NULL,
  liquidation_bonus int NOT NULL, liquidation_protocol_fee int NOT NULL, reserve_factor int NOT NULL,
  borrow_cap bigint NOT NULL, supply_cap bigint NOT NULL, active boolean NOT NULL,
  frozen boolean NOT NULL, paused boolean NOT NULL, borrowing_enabled boolean NOT NULL,
  flashloan_enabled boolean NOT NULL,
  PRIMARY KEY (asset, block));

CREATE TABLE IF NOT EXISTS aave.emodes (
  category int NOT NULL, block bigint NOT NULL, ts timestamptz NOT NULL, label text NOT NULL,
  ltv int NOT NULL, liquidation_threshold int NOT NULL, liquidation_bonus int NOT NULL,
  isolated boolean NOT NULL, collateral text[] NOT NULL, borrowable text[] NOT NULL,
  ltvzero text[] NOT NULL,
  PRIMARY KEY (category, block));
