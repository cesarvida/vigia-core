-- Qué mercados son de fiar: cualquiera puede crear uno con un token inventado.

CREATE TABLE tokens (
  chain_id int NOT NULL DEFAULT 8453, address text NOT NULL, symbol text, decimals smallint,
  total_supply numeric, updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (chain_id, address));
COMMENT ON COLUMN tokens.symbol IS
  'Solo para leerlo: cualquiera puede crear otro token con el mismo símbolo';

ALTER TABLE markets ADD COLUMN status text, ADD COLUMN status_at timestamptz;
COMMENT ON COLUMN markets.status IS
  'ok, o por qué sus cifras en dólares no son de fiar hoy. Vacío: aún no se ha revisado';
COMMENT ON COLUMN markets.status_at IS 'Desde cuándo';
