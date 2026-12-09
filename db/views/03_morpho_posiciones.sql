-- Movimientos de las posiciones de Morpho Blue: cada evento, como una suma o una resta.
-- Sumándolos hasta un bloque se obtiene el saldo en ese momento (src/vigia/indexer/morpho_posiciones.py).

-- Por usuario y mercado: participaciones de deuda y garantía.
CREATE OR REPLACE VIEW morpho.position_changes AS
  SELECT chain_id, block, ts, log_index, id, on_behalf AS address, shares AS borrow_shares,
         0::numeric AS collateral
  FROM morpho.borrow
UNION ALL
  SELECT chain_id, block, ts, log_index, id, on_behalf, -shares, 0 FROM morpho.repay
UNION ALL
  SELECT chain_id, block, ts, log_index, id, on_behalf, 0, assets FROM morpho.supply_collateral
UNION ALL
  SELECT chain_id, block, ts, log_index, id, on_behalf, 0, -assets FROM morpho.withdraw_collateral
UNION ALL
  -- La deuda incobrable (bad debt) también se le borra al usuario: la pagan los prestamistas.
  SELECT chain_id, block, ts, log_index, id, borrower, -(repaid_shares + bad_debt_shares), -seized_assets
  FROM morpho.liquidate;

-- Por mercado: deuda total, en activos y en participaciones. Los intereses suben los activos sin
-- crear participaciones: por eso cada participación vale cada vez más.
CREATE OR REPLACE VIEW morpho.debt_changes AS
  SELECT chain_id, block, ts, log_index, id, assets AS borrow_assets, shares AS borrow_shares
  FROM morpho.borrow
UNION ALL
  SELECT chain_id, block, ts, log_index, id, -assets, -shares FROM morpho.repay
UNION ALL
  SELECT chain_id, block, ts, log_index, id, -(repaid_assets + bad_debt_assets),
         -(repaid_shares + bad_debt_shares)
  FROM morpho.liquidate
UNION ALL
  SELECT chain_id, block, ts, log_index, id, interest, 0 FROM morpho.accrue_interest;
