-- Garantías y e-Mode de Aave V3 hasta el mismo bloque que aave.position_state.
-- Se pueden borrar y volver a calcular (src/vigia/indexer/aave_posiciones.py).

-- Depósitos que cuentan como garantía: si la fila está, cuenta; si no, no.
CREATE TABLE aave.collateral_state (
  chain_id int NOT NULL DEFAULT 8453, reserve bytea NOT NULL, address bytea NOT NULL,
  PRIMARY KEY (chain_id, reserve, address));

-- Categoría e-Mode de cada usuario. Solo los que tienen una (la 0 es «sin e-Mode»).
CREATE TABLE aave.emode_state (
  chain_id int NOT NULL DEFAULT 8453, address bytea NOT NULL, category int NOT NULL,
  PRIMARY KEY (chain_id, address));
