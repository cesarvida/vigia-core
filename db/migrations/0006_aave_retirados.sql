-- Aave puede retirar un activo o una categoría e-Mode. Se apunta con otra fila, marcada como
-- retirada: desde ese bloque ya no cuenta.
ALTER TABLE aave.reserves ADD COLUMN retired boolean NOT NULL DEFAULT false;
ALTER TABLE aave.emodes ADD COLUMN retired boolean NOT NULL DEFAULT false;
