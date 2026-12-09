-- Generado por scripts/generar_vistas.py a partir del ABI oficial. No editar a mano.

-- Palabra número ``palabra`` (desde 0) de 32 bytes, como entero sin signo exacto.
CREATE OR REPLACE FUNCTION abi_uint(datos bytea, palabra int) RETURNS numeric
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT ('0x' || encode(substring(datos FROM palabra * 32 + 1 FOR 32), 'hex'))::numeric
$$;

-- Lo mismo como dirección: los 20 últimos bytes de la palabra.
CREATE OR REPLACE FUNCTION abi_address(datos bytea, palabra int) RETURNS bytea
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT substring(datos FROM palabra * 32 + 13 FOR 20)
$$;

CREATE SCHEMA IF NOT EXISTS morpho;

-- CreateMarket(bytes32,(address,address,address,address,uint256))
CREATE OR REPLACE VIEW morpho.create_market AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(data, 0) AS loan_token,
  abi_address(data, 1) AS collateral_token,
  abi_address(data, 2) AS oracle,
  abi_address(data, 3) AS irm,
  abi_uint(data, 4) AS lltv
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xac4b2400f169220b0c0afdde7a0b32e775ba727ea1cb30b35f935cdaab8683ac'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- Supply(bytes32,address,address,uint256,uint256)
CREATE OR REPLACE VIEW morpho.supply AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(topic2, 0) AS caller,
  abi_address(topic3, 0) AS on_behalf,
  abi_uint(data, 0) AS assets,
  abi_uint(data, 1) AS shares
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xedf8870433c83823eb071d3df1caa8d008f12f6440918c20d75a3602cda30fe0'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- Withdraw(bytes32,address,address,address,uint256,uint256)
CREATE OR REPLACE VIEW morpho.withdraw AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(data, 0) AS caller,
  abi_address(topic2, 0) AS on_behalf,
  abi_address(topic3, 0) AS receiver,
  abi_uint(data, 1) AS assets,
  abi_uint(data, 2) AS shares
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xa56fc0ad5702ec05ce63666221f796fb62437c32db1aa1aa075fc6484cf58fbf'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- Borrow(bytes32,address,address,address,uint256,uint256)
CREATE OR REPLACE VIEW morpho.borrow AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(data, 0) AS caller,
  abi_address(topic2, 0) AS on_behalf,
  abi_address(topic3, 0) AS receiver,
  abi_uint(data, 1) AS assets,
  abi_uint(data, 2) AS shares
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x570954540bed6b1304a87dfe815a5eda4a648f7097a16240dcd85c9b5fd42a43'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- Repay(bytes32,address,address,uint256,uint256)
CREATE OR REPLACE VIEW morpho.repay AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(topic2, 0) AS caller,
  abi_address(topic3, 0) AS on_behalf,
  abi_uint(data, 0) AS assets,
  abi_uint(data, 1) AS shares
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x52acb05cebbd3cd39715469f22afbf5a17496295ef3bc9bb5944056c63ccaa09'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- SupplyCollateral(bytes32,address,address,uint256)
CREATE OR REPLACE VIEW morpho.supply_collateral AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(topic2, 0) AS caller,
  abi_address(topic3, 0) AS on_behalf,
  abi_uint(data, 0) AS assets
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xa3b9472a1399e17e123f3c2e6586c23e504184d504de59cdaa2b375e880c6184'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- WithdrawCollateral(bytes32,address,address,address,uint256)
CREATE OR REPLACE VIEW morpho.withdraw_collateral AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(data, 0) AS caller,
  abi_address(topic2, 0) AS on_behalf,
  abi_address(topic3, 0) AS receiver,
  abi_uint(data, 1) AS assets
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xe80ebd7cc9223d7382aab2e0d1d6155c65651f83d53c8b9b06901d167e321142'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)
CREATE OR REPLACE VIEW morpho.liquidate AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_address(topic2, 0) AS caller,
  abi_address(topic3, 0) AS borrower,
  abi_uint(data, 0) AS repaid_assets,
  abi_uint(data, 1) AS repaid_shares,
  abi_uint(data, 2) AS seized_assets,
  abi_uint(data, 3) AS bad_debt_assets,
  abi_uint(data, 4) AS bad_debt_shares
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xa4946ede45d0c6f06a0f5ce92c9ad3b4751452d2fe0e25010783bcab57a67e41'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';

-- AccrueInterest(bytes32,uint256,uint256,uint256)
CREATE OR REPLACE VIEW morpho.accrue_interest AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  substring(topic1 FROM 1 FOR 32) AS id,
  abi_uint(data, 0) AS prev_borrow_rate,
  abi_uint(data, 1) AS interest,
  abi_uint(data, 2) AS fee_shares
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x9d9bd501d0657d7dfe415f779a620a62b78bc508ddc0891fbbd8b7ac0f8fce87'
  AND address = '\xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb';
