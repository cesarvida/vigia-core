-- Movimientos de las posiciones de Aave V3: cada evento, como una suma o una resta.
-- Sumándolos hasta un bloque se obtiene el saldo en ese momento (src/vigia/indexer/aave_posiciones.py).
--
-- Aave no apunta importes sino saldos escalados: importe / índice. El índice de cada activo crece con
-- los intereses, así que el saldo escalado no cambia y lo que vale sí:
--   depositado = saldo escalado · índice de liquidez / 10^27
--   deuda      = deuda escalada · índice de deuda    / 10^27
-- Los eventos del Pool dan importes; para pasarlos a escalados hace falta el índice de ese momento,
-- que Aave publica en el evento ReserveDataUpdated cada vez que se usa el activo.

-- Importe → escalado, redondeando como el contrato (WadRayMath.sol). Hasta la v3.4, a la mitad.
-- Desde la v3.5 (revisión 9 del Pool, que Base estrenó en el bloque 33.885.416), siempre a favor de
-- Aave: hacia arriba lo que el usuario debe o se lleva, hacia abajo lo que aporta o devuelve.
-- Sin índice (NULL) divide por cero: mejor un error que un saldo mal calculado.
CREATE OR REPLACE FUNCTION aave.escalar(importe numeric, indice numeric, bloque bigint,
                                        arriba boolean)
RETURNS numeric LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT CASE
    WHEN bloque < 33885416
      THEN div(importe * 1e27 + div(coalesce(indice, 0), 2), coalesce(indice, 0))
    WHEN arriba THEN div(importe * 1e27 + coalesce(indice, 0) - 1, coalesce(indice, 0))
    ELSE div(importe * 1e27, coalesce(indice, 0))
  END
$$;

-- La liquidación a la que pertenece una deuda incobrable: la primera de ese usuario y activo que
-- sale después en la misma transacción. Devuelve su posición, o NULL si no hay ninguna.
CREATE OR REPLACE FUNCTION aave.pareja(tx bytea, usuario bytea, activo bytea, posicion int)
RETURNS int LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT min(l.log_index) FROM aave.liquidation_call AS l
  WHERE l.tx_hash = tx AND l.user_address = usuario AND l.debt_asset = activo
    AND l.log_index > posicion
$$;

-- El activo de cada aToken.
CREATE OR REPLACE VIEW aave.atokens AS
  SELECT DISTINCT chain_id, decode(substring(a_token FROM 3), 'hex') AS a_token,
         decode(substring(asset FROM 3), 'hex') AS asset
  FROM aave.reserves;

-- Movimientos de los bloques desde + 1 hasta hasta, por usuario y activo: aTokens (lo depositado)
-- y deuda, los dos escalados. Es una función y no una vista para que solo lea esos bloques.
--
-- El índice de cada evento es el de ese activo en ese bloque: el del ReserveDataUpdated anterior
-- o, si no hay, el del siguiente. Dentro de un bloque no cambia, porque los intereses se apuntan
-- por segundos. Y como los índices solo crecen, «el último anterior» es el máximo hasta ahí: así se
-- calcula para millones de eventos con una sola ordenación, sin buscarlos uno a uno.
DROP FUNCTION IF EXISTS aave.position_changes(bigint, bigint);
CREATE FUNCTION aave.position_changes(desde bigint, hasta bigint)
RETURNS TABLE (block bigint, log_index int, reserve bytea, address bytea, scaled_balance numeric,
               scaled_debt numeric)
LANGUAGE sql STABLE PARALLEL SAFE AS $$
WITH sucesos AS (
    -- de_deuda: si mueve deuda o aTokens; signo: si suma o resta; arriba: cómo redondea (v3.5).
    SELECT r.block, r.log_index, r.reserve, NULL::bytea AS address, NULL::numeric AS importe,
           NULL::boolean AS de_deuda, NULL::int AS signo, NULL::boolean AS arriba,
           r.liquidity_index AS liquidez, r.variable_borrow_index AS deuda
    FROM aave.reserve_data_updated AS r
    WHERE r.block > desde AND r.block <= hasta
  UNION ALL
    SELECT e.block, e.log_index, e.reserve, e.on_behalf_of, e.amount, false, 1, false, NULL, NULL
    FROM aave.supply AS e WHERE e.block > desde AND e.block <= hasta
  UNION ALL
    SELECT e.block, e.log_index, e.reserve, e.user_address, e.amount, false, -1, true, NULL, NULL
    FROM aave.withdraw AS e WHERE e.block > desde AND e.block <= hasta
  UNION ALL
    SELECT e.block, e.log_index, e.reserve, e.on_behalf_of, e.amount, true, 1, true, NULL, NULL
    FROM aave.borrow AS e WHERE e.block > desde AND e.block <= hasta
  UNION ALL
    SELECT e.block, e.log_index, e.reserve, e.user_address, e.amount, true, -1, false, NULL, NULL
    FROM aave.repay AS e WHERE e.block > desde AND e.block <= hasta
  UNION ALL
    -- Devolver con aTokens: se queman los del que paga, que es el mismo usuario.
    SELECT e.block, e.log_index, e.reserve, e.repayer, e.amount, false, -1, true, NULL, NULL
    FROM aave.repay AS e WHERE e.block > desde AND e.block <= hasta AND e.use_a_tokens
  UNION ALL
    -- Liquidación: se le quita deuda al usuario... Si le queda deuda incobrable de ese activo (desde
    -- la v3.3), el contrato quema las dos juntas, con un solo redondeo. Su DeficitCreated sale
    -- antes que el LiquidationCall, que va al final: es de la siguiente liquidación (aave.pareja).
    SELECT e.block, e.log_index, e.debt_asset, e.user_address,
           e.debt_to_cover + coalesce((
             SELECT sum(d.amount_created) FROM aave.deficit_created AS d
             WHERE d.tx_hash = e.tx_hash AND d.block = e.block
               AND aave.pareja(d.tx_hash, d.user_address, d.debt_asset, d.log_index) = e.log_index
           ), 0),
           true, -1, false, NULL, NULL
    FROM aave.liquidation_call AS e
    WHERE e.block > desde AND e.block <= hasta
  UNION ALL
    -- ... y garantía. Si el liquidador se queda los aTokens, el traspaso sale en BalanceTransfer; si
    -- no, se queman. La comisión de Aave va a su tesorería, también con BalanceTransfer.
    SELECT e.block, e.log_index, e.collateral_asset, e.user_address,
           e.liquidated_collateral_amount, false, -1, true, NULL, NULL
    FROM aave.liquidation_call AS e
    WHERE e.block > desde AND e.block <= hasta AND NOT e.receive_a_token
  UNION ALL
    -- Deuda incobrable (desde la v3.3): se borra al usuario y la cubre después Aave. La de los
    -- activos que no se liquidan en esa transacción; la otra ya va con la liquidación.
    SELECT e.block, e.log_index, e.debt_asset, e.user_address, e.amount_created, true, -1, false,
           NULL, NULL
    FROM aave.deficit_created AS e
    WHERE e.block > desde AND e.block <= hasta
      AND aave.pareja(e.tx_hash, e.user_address, e.debt_asset, e.log_index) IS NULL
  UNION ALL
    -- Cubrir la deuda incobrable quema aTokens del que la cubre (el módulo Umbrella).
    SELECT e.block, e.log_index, e.reserve, e.caller, e.amount_covered, false, -1, true, NULL, NULL
    FROM aave.deficit_covered AS e WHERE e.block > desde AND e.block <= hasta
),
con_indices AS (
  SELECT s.*,
         max(s.liquidez) OVER antes AS liquidez_antes, max(s.deuda) OVER antes AS deuda_antes,
         max(s.block) FILTER (WHERE s.liquidez IS NOT NULL) OVER antes AS bloque_antes,
         min(s.liquidez) OVER despues AS liquidez_despues, min(s.deuda) OVER despues AS deuda_despues,
         min(s.block) FILTER (WHERE s.liquidez IS NOT NULL) OVER despues AS bloque_despues
  FROM sucesos AS s
  -- «Después» recorre el activo al revés: así las dos son acumuladas y cada fila cuesta lo mismo.
  -- (Con un marco «desde aquí hasta el final», min() se recalcularía entero en cada fila.)
  WINDOW antes AS (PARTITION BY s.reserve ORDER BY s.block, s.log_index),
         despues AS (PARTITION BY s.reserve ORDER BY s.block DESC, s.log_index DESC)
),
escalados AS (
  SELECT c.block, c.log_index, c.reserve, c.address, c.de_deuda,
         c.signo * aave.escalar(
           c.importe,
           CASE WHEN c.bloque_antes = c.block
                THEN CASE WHEN c.de_deuda THEN c.deuda_antes ELSE c.liquidez_antes END
                WHEN c.bloque_despues = c.block
                THEN CASE WHEN c.de_deuda THEN c.deuda_despues ELSE c.liquidez_despues END
           END,
           c.block, c.arriba) AS cantidad
  FROM con_indices AS c
  WHERE c.importe IS NOT NULL
)
  SELECT x.block, x.log_index, x.reserve, x.address,
         CASE WHEN x.de_deuda THEN 0 ELSE x.cantidad END,
         CASE WHEN x.de_deuda THEN x.cantidad ELSE 0 END
  FROM escalados AS x
UNION ALL
  -- Lo que gana Aave (parte de los intereses) se lo da en aTokens a su tesorería. Esa transacción
  -- no publica el índice: se calcula como el contrato, con el último índice y su tasa de interés.
  -- (LEFT JOIN: si no hubiera índice, la fila no desaparece, sino que da error al dividir.)
  SELECT e.block, e.log_index, e.reserve, '\xba9424d650a4f5c80a0da641254d1acce2a37057'::bytea,
         aave.escalar(e.amount_minted, i.liquidez, e.block, true), 0
  FROM aave.minted_to_treasury AS e
  LEFT JOIN LATERAL (
    SELECT div((1e27 + div(r.liquidity_rate * extract(epoch FROM e.ts - r.ts), 31536000))
               * r.liquidity_index + 5e26, 1e27) AS liquidez
    FROM aave.reserve_data_updated AS r
    WHERE r.reserve = e.reserve AND r.block <= e.block
      AND (r.block, r.log_index) < (e.block, e.log_index)
    ORDER BY r.block DESC, r.log_index DESC LIMIT 1) AS i ON true
  WHERE e.block > desde AND e.block <= hasta
UNION ALL
  -- Traspasos de aTokens: el importe ya viene escalado. Solo los de aTokens que ya están en
  -- aave.reserves: aave_posiciones comprueba antes que no falte ninguno.
  SELECT e.block, e.log_index, r.asset, e.from_address, -e.value, 0
  FROM aave.balance_transfer AS e JOIN aave.atokens AS r USING (chain_id, a_token)
  WHERE e.block > desde AND e.block <= hasta
UNION ALL
  SELECT e.block, e.log_index, r.asset, e.to_address, e.value, 0
  FROM aave.balance_transfer AS e JOIN aave.atokens AS r USING (chain_id, a_token)
  WHERE e.block > desde AND e.block <= hasta
$$;
