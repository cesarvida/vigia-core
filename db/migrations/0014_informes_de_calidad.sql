-- Informes de calidad: uno por cada día (UTC) de la cadena, con lo que ha salido en cada control.

CREATE TABLE quality_reports (
  chain_id int NOT NULL DEFAULT 8453, day date NOT NULL,
  result text NOT NULL CHECK (result IN ('ok', 'failed', 'incomplete')),
  first_block bigint, last_block bigint,
  tried_at timestamptz NOT NULL, attempts int NOT NULL DEFAULT 1, error text,
  PRIMARY KEY (chain_id, day));
COMMENT ON COLUMN quality_reports.result IS
  'failed: algún dato está mal. incomplete: algo no se ha podido mirar, y se volverá a intentar';
COMMENT ON COLUMN quality_reports.error IS
  'Por qué se cortó el último intento. Los controles guardados son entonces los del anterior';

CREATE TABLE quality_checks (
  chain_id int NOT NULL DEFAULT 8453, day date NOT NULL, position smallint NOT NULL,
  name text NOT NULL, checked bigint NOT NULL,
  failures text[] NOT NULL, warnings text[] NOT NULL, unchecked text[] NOT NULL,
  PRIMARY KEY (chain_id, day, position),
  FOREIGN KEY (chain_id, day) REFERENCES quality_reports ON DELETE CASCADE);
COMMENT ON COLUMN quality_checks.checked IS 'Cuántas cosas ha mirado. Con 0 no se aprueba';
COMMENT ON COLUMN quality_checks.unchecked IS
  'Lo que no se ha podido mirar porque un servicio de fuera no ha contestado';
