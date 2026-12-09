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

CREATE SCHEMA IF NOT EXISTS aave;

-- Supply(address,address,address,uint256,uint16)
CREATE OR REPLACE VIEW aave.supply AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_address(data, 0) AS user_address,
  abi_address(topic2, 0) AS on_behalf_of,
  abi_uint(data, 1) AS amount,
  abi_uint(topic3, 0) AS referral_code
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x2b627736bca15cd5381dcf80b0bf11fd197d01a037c52b927a881a10fb73ba61'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- Withdraw(address,address,address,uint256)
CREATE OR REPLACE VIEW aave.withdraw AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_address(topic2, 0) AS user_address,
  abi_address(topic3, 0) AS to_address,
  abi_uint(data, 0) AS amount
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x3115d1449a7b732c986cba18244e897a450f61e1bb8d589cd2e69e6c8924f9f7'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- Borrow(address,address,address,uint256,uint8,uint256,uint16)
CREATE OR REPLACE VIEW aave.borrow AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_address(data, 0) AS user_address,
  abi_address(topic2, 0) AS on_behalf_of,
  abi_uint(data, 1) AS amount,
  abi_uint(data, 2) AS interest_rate_mode,
  abi_uint(data, 3) AS borrow_rate,
  abi_uint(topic3, 0) AS referral_code
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xb3d084820fb1a9decffb176436bd02558d15fac9b0ddfed8c465bc7359d7dce0'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- Repay(address,address,address,uint256,bool)
CREATE OR REPLACE VIEW aave.repay AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_address(topic2, 0) AS user_address,
  abi_address(topic3, 0) AS repayer,
  abi_uint(data, 0) AS amount,
  abi_uint(data, 1) <> 0 AS use_a_tokens
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xa534c8dbe71f871f9f3530e97a74601fea17b426cae02e1c5aee42c96c784051'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- LiquidationCall(address,address,address,uint256,uint256,address,bool)
CREATE OR REPLACE VIEW aave.liquidation_call AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS collateral_asset,
  abi_address(topic2, 0) AS debt_asset,
  abi_address(topic3, 0) AS user_address,
  abi_uint(data, 0) AS debt_to_cover,
  abi_uint(data, 1) AS liquidated_collateral_amount,
  abi_address(data, 2) AS liquidator,
  abi_uint(data, 3) <> 0 AS receive_a_token
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- ReserveDataUpdated(address,uint256,uint256,uint256,uint256,uint256)
CREATE OR REPLACE VIEW aave.reserve_data_updated AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_uint(data, 0) AS liquidity_rate,
  abi_uint(data, 1) AS stable_borrow_rate,
  abi_uint(data, 2) AS variable_borrow_rate,
  abi_uint(data, 3) AS liquidity_index,
  abi_uint(data, 4) AS variable_borrow_index
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x804c9b842b2748a22bb64b345453a3de7ca54a6ca45ce00d415894979e22897a'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- ReserveUsedAsCollateralEnabled(address,address)
CREATE OR REPLACE VIEW aave.reserve_used_as_collateral_enabled AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_address(topic2, 0) AS user_address
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x00058a56ea94653cdf4f152d227ace22d4c00ad99e2a43f58cb7d9e3feb295f2'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- ReserveUsedAsCollateralDisabled(address,address)
CREATE OR REPLACE VIEW aave.reserve_used_as_collateral_disabled AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_address(topic2, 0) AS user_address
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x44c58d81365b66dd4b1a7f36c25aa97b8c71c361ee4937adc1a00000227db5dd'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- UserEModeSet(address,uint8)
CREATE OR REPLACE VIEW aave.user_e_mode_set AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS user_address,
  abi_uint(data, 0) AS category_id
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xd728da875fc88944cbf17638bcbe4af0eedaef63becd1d1c57cc097eb4608d84'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- DeficitCreated(address,address,uint256)
CREATE OR REPLACE VIEW aave.deficit_created AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS user_address,
  abi_address(topic2, 0) AS debt_asset,
  abi_uint(data, 0) AS amount_created
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x2bccfb3fad376d59d7accf970515eb77b2f27b082c90ed0fb15583dd5a942699'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- DeficitCovered(address,address,uint256)
CREATE OR REPLACE VIEW aave.deficit_covered AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_address(data, 0) AS caller,
  abi_uint(data, 1) AS amount_covered
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x84b203e49f1a4b553088061534231969a68ad1c81be192205e96d23a206cb26a'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- MintedToTreasury(address,uint256)
CREATE OR REPLACE VIEW aave.minted_to_treasury AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS reserve,
  abi_uint(data, 0) AS amount_minted
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\xbfa21aa5d5f9a1f0120a95e7c0749f389863cbdbfff531aa7339077a5bc919de'
  AND address = '\xa238dd80c259a72e81d7e4664a9801593f98d1c5';

-- BalanceTransfer(address,address,uint256,uint256)
CREATE OR REPLACE VIEW aave.balance_transfer AS SELECT
  chain_id,
  block,
  ts,
  tx_hash,
  log_index,
  finalized,
  abi_address(topic1, 0) AS from_address,
  abi_address(topic2, 0) AS to_address,
  abi_uint(data, 0) AS value,
  abi_uint(data, 1) AS index,
  address AS a_token
FROM events_raw
WHERE chain_id = 8453
  AND topic0 = '\x4beccb90f994c31aced7a23b5611020728a23d8ec5cddd1a3e9d97b96fda8666'
  AND address IN (SELECT decode(substring(a_token FROM 3), 'hex') FROM aave.reserves WHERE chain_id = 8453);
