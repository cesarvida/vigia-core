-- Qué depósitos de Aave V3 cuentan como garantía y en qué categoría e-Mode está cada usuario
-- (src/vigia/indexer/aave_posiciones.py).
--
-- No son sumas sino interruptores: vale lo último que se hizo. El Pool avisa cada vez que cambian
-- con ReserveUsedAsCollateralEnabled/Disabled (por usuario y activo) y UserEModeSet (por usuario;
-- la categoría 0 es «sin e-Mode»). Así que basta con el último evento de cada uno.

-- Último cambio de cada garantía en el tramo (desde, hasta]: true si se activó, false si se quitó.
DROP FUNCTION IF EXISTS aave.collateral_changes(bigint, bigint);
CREATE FUNCTION aave.collateral_changes(desde bigint, hasta bigint)
RETURNS TABLE (reserve bytea, address bytea, enabled boolean)
LANGUAGE sql STABLE AS $$
  SELECT DISTINCT ON (c.reserve, c.user_address) c.reserve, c.user_address, c.enabled
  FROM (
    SELECT block, log_index, reserve, user_address, true AS enabled
    FROM aave.reserve_used_as_collateral_enabled WHERE block > desde AND block <= hasta
    UNION ALL
    SELECT block, log_index, reserve, user_address, false
    FROM aave.reserve_used_as_collateral_disabled WHERE block > desde AND block <= hasta
  ) AS c
  ORDER BY c.reserve, c.user_address, c.block DESC, c.log_index DESC
$$;

-- Última categoría e-Mode de cada usuario en el tramo (desde, hasta].
DROP FUNCTION IF EXISTS aave.emode_changes(bigint, bigint);
CREATE FUNCTION aave.emode_changes(desde bigint, hasta bigint)
RETURNS TABLE (address bytea, category int)
LANGUAGE sql STABLE AS $$
  SELECT DISTINCT ON (e.user_address) e.user_address, e.category_id::int
  FROM aave.user_e_mode_set AS e
  WHERE e.block > desde AND e.block <= hasta
  ORDER BY e.user_address, e.block DESC, e.log_index DESC
$$;
