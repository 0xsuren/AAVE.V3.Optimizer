
#!/usr/bin/env python3
import argparse
import copy
import json
import math
import os
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

AAVE_V3_POOL = "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"
AAVE_V3_ORACLE = "0x54586bE62E3c3580375aE3723C145253060Ca0C2"
WETH = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
USDC = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"

GET_ASSET_PRICE_SELECTOR = "0xb3596f07"
BASE_CURRENCY_UNIT_SELECTOR = "0x8c89b64f"
GET_RESERVE_DATA_SELECTOR = "0x35ea6a75"
BALANCE_OF_SELECTOR = "0x70a08231"
DECIMALS_SELECTOR = "0x313ce567"

RAY = 1e27
BPS = 10000.0


@dataclass
class WorldState:
    name: str
    collateral_tokens: float
    debt_tokens: float
    borrow_rate_multiplier: float = 1.0
    gas_usd: float = 0.0
    slippage_usd: float = 0.0
    fee_usd: float = 0.0
    penalty_usd: float = 0.0
    liquidations: int = 0
    actions: Dict[str, int] = field(default_factory=dict)

    def touch_action(self, name: str):
        self.actions[name] = self.actions.get(name, 0) + 1


def http_post_json(url: str, payload: dict):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "shield-sim/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode("utf-8"))


def rpc_call(rpc_url: str, method: str, params, retries: int = 4):
    for i in range(retries):
        try:
            resp = http_post_json(rpc_url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            if "error" in resp:
                raise RuntimeError(f"RPC error {method}: {resp['error']}")
            return resp["result"]
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(0.6 * (i + 1))
    raise RuntimeError("unreachable")


def parse_hex_int(v: str) -> int:
    return int(v, 16)


def to_usd6(v: float) -> int:
    return int(round(v * 1_000_000))


def encode_address_call(selector: str, address: str) -> str:
    clean = address.lower().replace("0x", "")
    return selector + ("0" * 24) + clean


def decode_words(data_hex: str) -> List[int]:
    raw = data_hex[2:] if data_hex.startswith("0x") else data_hex
    if len(raw) % 64 != 0:
        raise RuntimeError("Invalid ABI word length")
    return [int(raw[i:i + 64], 16) for i in range(0, len(raw), 64)]


def word_to_address(word: int) -> str:
    return "0x" + format(word & ((1 << 160) - 1), "040x")


def get_block(rpc_url: str, block_number: int, cache: Dict[int, dict]) -> dict:
    if block_number in cache:
        return cache[block_number]
    blk = rpc_call(rpc_url, "eth_getBlockByNumber", [hex(block_number), False])
    cache[block_number] = blk
    return blk


def get_base_currency_unit(rpc_url: str) -> int:
    result = rpc_call(rpc_url, "eth_call", [{"to": AAVE_V3_ORACLE, "data": BASE_CURRENCY_UNIT_SELECTOR}, "latest"])
    v = int(result, 16) if result and result != "0x" else 0
    return v if v > 0 else 100_000_000


def get_token_decimals(rpc_url: str, token: str, cache: Dict[str, int]) -> int:
    token = token.lower()
    if token in cache:
        return cache[token]
    result = rpc_call(rpc_url, "eth_call", [{"to": token, "data": DECIMALS_SELECTOR}, "latest"])
    d = int(result, 16) if result and result != "0x" else 18
    cache[token] = d
    return d


def get_asset_price_base(rpc_url: str, asset: str, block_number: int, cache: Dict[Tuple[str, int], int]) -> int:
    key = (asset.lower(), block_number)
    if key in cache:
        return cache[key]
    calldata = encode_address_call(GET_ASSET_PRICE_SELECTOR, asset)
    result = rpc_call(rpc_url, "eth_call", [{"to": AAVE_V3_ORACLE, "data": calldata}, hex(block_number)])
    value = int(result, 16) if result and result != "0x" else 0
    cache[key] = value
    return value


def get_reserve_data(rpc_url: str, asset: str, block_number: int, cache: Dict[Tuple[str, int], dict]) -> dict:
    key = (asset.lower(), block_number)
    if key in cache:
        return cache[key]

    calldata = encode_address_call(GET_RESERVE_DATA_SELECTOR, asset)
    result = rpc_call(rpc_url, "eth_call", [{"to": AAVE_V3_POOL, "data": calldata}, hex(block_number)])
    words = decode_words(result)
    if len(words) < 15:
        raise RuntimeError("Unexpected reserve data response length")

    config = words[0]
    liq_threshold_bps = (config >> 16) & 0xFFFF

    reserve = {
        "configuration": config,
        "liquidity_rate_apr": words[2] / RAY,
        "variable_borrow_rate_apr": words[4] / RAY,
        "liquidation_threshold_bps": int(liq_threshold_bps),
        "a_token": word_to_address(words[8]),
    }
    cache[key] = reserve
    return reserve


def get_erc20_balance(rpc_url: str, token: str, owner: str, block_number: int, cache: Dict[Tuple[str, str, int], int]) -> int:
    key = (token.lower(), owner.lower(), block_number)
    if key in cache:
        return cache[key]

    calldata = encode_address_call(BALANCE_OF_SELECTOR, owner)
    result = rpc_call(rpc_url, "eth_call", [{"to": token, "data": calldata}, hex(block_number)])
    balance = int(result, 16) if result and result != "0x" else 0
    cache[key] = balance
    return balance


def gas_cost_usd(gas_units: int, base_fee_wei: int, priority_fee_wei: int, weth_price_usd: float) -> float:
    wei_cost = gas_units * (base_fee_wei + priority_fee_wei)
    return (wei_cost / 1e18) * weth_price_usd


def compute_hf(collateral_usd: float, debt_usd: float, liq_threshold_bps: int) -> float:
    if debt_usd <= 0:
        return float("inf")
    return (collateral_usd * (liq_threshold_bps / 10000.0)) / debt_usd


def risk_score(hf: float) -> float:
    if math.isinf(hf):
        return 0.0
    if hf <= 1.0:
        return 1.0
    if hf >= 1.30:
        return 0.0
    return max(0.0, min(1.0, (1.30 - hf) / 0.30))


def world_values(state: WorldState, col_price_usd: float, debt_price_usd: float) -> Tuple[float, float, float]:
    c = max(0.0, state.collateral_tokens) * col_price_usd
    d = max(0.0, state.debt_tokens) * debt_price_usd
    return c, d, c - d


def accrue_day(state: WorldState, supply_apr: float, borrow_apr: float):
    daily_supply = max(0.0, supply_apr) / 365.0
    daily_borrow = max(0.0, borrow_apr * state.borrow_rate_multiplier) / 365.0
    state.collateral_tokens *= (1.0 + daily_supply)
    state.debt_tokens *= (1.0 + daily_borrow)

def apply_leverage(state: WorldState, target_factor: float, col_price_usd: float, debt_price_usd: float, slippage_bps: float, fee_bps: float, gas_usd: float, day_actions: List[str]):
    c_usd, d_usd, equity = world_values(state, col_price_usd, debt_price_usd)
    if equity <= 0:
        return

    target_collateral = equity * target_factor
    if target_collateral <= c_usd:
        return

    delta_collateral = target_collateral - c_usd
    k = max(0.05, 1.0 - (slippage_bps / BPS))
    borrow_usd = delta_collateral / k

    fee_usd = borrow_usd * (fee_bps / BPS)
    slippage_usd = max(0.0, borrow_usd - delta_collateral)

    state.collateral_tokens += delta_collateral / max(col_price_usd, 1e-9)
    state.debt_tokens += (borrow_usd + fee_usd) / max(debt_price_usd, 1e-9)

    state.gas_usd += gas_usd
    state.slippage_usd += slippage_usd
    state.fee_usd += fee_usd

    state.touch_action("leverage")
    day_actions.append(f"{state.name}:leverage")


def apply_repay_from_collateral(state: WorldState, repay_usd_target: float, col_price_usd: float, debt_price_usd: float, slippage_bps: float, fee_bps: float, gas_usd: float, action_name: str, day_actions: List[str]):
    if repay_usd_target <= 0:
        return

    c_usd, d_usd, _ = world_values(state, col_price_usd, debt_price_usd)
    repay_usd_target = min(repay_usd_target, d_usd)
    if repay_usd_target <= 0 or c_usd <= 0:
        return

    k = max(0.05, 1.0 - (slippage_bps / BPS))
    f = max(0.0, 1.0 - (fee_bps / BPS))
    sell_usd = repay_usd_target / max(1e-9, (k * f))
    sell_usd = min(sell_usd, c_usd)

    debt_received = sell_usd * k
    fee_usd = debt_received * (fee_bps / BPS)
    repay_usd = max(0.0, debt_received - fee_usd)

    slippage_usd = max(0.0, sell_usd - debt_received)

    state.collateral_tokens -= sell_usd / max(col_price_usd, 1e-9)
    state.debt_tokens -= repay_usd / max(debt_price_usd, 1e-9)
    if state.debt_tokens < 0:
        state.debt_tokens = 0.0
    if state.collateral_tokens < 0:
        state.collateral_tokens = 0.0

    state.gas_usd += gas_usd
    state.slippage_usd += slippage_usd
    state.fee_usd += fee_usd

    state.touch_action(action_name)
    day_actions.append(f"{state.name}:{action_name}")


def apply_deleverage_to_target_hf(state: WorldState, target_hf: float, liq_threshold_bps: int, col_price_usd: float, debt_price_usd: float, slippage_bps: float, fee_bps: float, gas_usd: float, action_name: str, day_actions: List[str]):
    c_usd, d_usd, _ = world_values(state, col_price_usd, debt_price_usd)
    hf = compute_hf(c_usd, d_usd, liq_threshold_bps)
    if math.isinf(hf) or hf >= target_hf or d_usd <= 0:
        return

    lt = liq_threshold_bps / 10000.0
    k = max(0.05, (1.0 - slippage_bps / BPS) * (1.0 - fee_bps / BPS))

    numerator = (lt * c_usd) - (target_hf * d_usd)
    denominator = lt - (target_hf * k)

    if denominator <= 1e-9:
        repay_target = d_usd * 0.35
    else:
        sell_usd = max(0.0, numerator / denominator)
        sell_usd = min(sell_usd, c_usd * 0.85)
        repay_target = sell_usd * k

    repay_target = max(0.0, min(repay_target, d_usd))
    apply_repay_from_collateral(state, repay_target, col_price_usd, debt_price_usd, slippage_bps, fee_bps, gas_usd, action_name, day_actions)


def apply_liquidation(state: WorldState, close_factor_bps: int, penalty_bps: float, slippage_bps: float, gas_usd: float, col_price_usd: float, debt_price_usd: float, day_actions: List[str]):
    c_usd, d_usd, _ = world_values(state, col_price_usd, debt_price_usd)
    if d_usd <= 0 or c_usd <= 0:
        return

    repay_usd = d_usd * (close_factor_bps / 10000.0)
    repay_usd = min(repay_usd, d_usd)

    seized_usd = repay_usd * (1.0 + penalty_bps / BPS)
    seized_usd = min(seized_usd, c_usd)

    penalty_usd = max(0.0, seized_usd - repay_usd)
    slippage_usd = repay_usd * (slippage_bps / BPS)

    state.debt_tokens -= repay_usd / max(debt_price_usd, 1e-9)
    state.collateral_tokens -= seized_usd / max(col_price_usd, 1e-9)

    if state.debt_tokens < 0:
        state.debt_tokens = 0.0
    if state.collateral_tokens < 0:
        state.collateral_tokens = 0.0

    state.gas_usd += gas_usd
    state.slippage_usd += slippage_usd
    state.penalty_usd += penalty_usd
    state.liquidations += 1

    state.touch_action("liquidation")
    day_actions.append(f"{state.name}:liquidation")


def apply_debt_swap(state: WorldState, col_price_usd: float, debt_price_usd: float, slippage_bps: float, fee_bps: float, gas_usd: float, new_rate_multiplier: float, day_actions: List[str]):
    _, d_usd, _ = world_values(state, col_price_usd, debt_price_usd)
    if d_usd <= 0:
        return

    slippage_usd = d_usd * (slippage_bps / BPS)
    fee_usd = d_usd * (fee_bps / BPS)

    state.debt_tokens += (slippage_usd + fee_usd) / max(debt_price_usd, 1e-9)
    state.gas_usd += gas_usd
    state.slippage_usd += slippage_usd
    state.fee_usd += fee_usd
    state.borrow_rate_multiplier = min(state.borrow_rate_multiplier, new_rate_multiplier)

    state.touch_action("debt_swap")
    day_actions.append(f"{state.name}:debt_swap")


def apply_auto_compound(state: WorldState, reward_apr: float, period_days: int, col_price_usd: float, slippage_bps: float, fee_bps: float, gas_usd: float, day_actions: List[str]):
    c_usd, _, _ = world_values(state, col_price_usd, 1.0)
    reward_usd = c_usd * reward_apr * (period_days / 365.0)
    if reward_usd <= 0:
        return

    slippage_usd = reward_usd * (slippage_bps / BPS)
    fee_usd = reward_usd * (fee_bps / BPS)
    net_reinvest = max(0.0, reward_usd - slippage_usd - fee_usd)

    state.collateral_tokens += net_reinvest / max(col_price_usd, 1e-9)
    state.gas_usd += gas_usd
    state.slippage_usd += slippage_usd
    state.fee_usd += fee_usd

    state.touch_action("auto_compound")
    day_actions.append(f"{state.name}:auto_compound")

def run_simulation(args):
    rpc_url = os.getenv("MAINNET_RPC_URL", "").strip()
    if not rpc_url:
        raise RuntimeError("MAINNET_RPC_URL is required")

    latest_block = parse_hex_int(rpc_call(rpc_url, "eth_blockNumber", []))
    blocks_per_day = args.blocks_per_day
    start_block = latest_block - (args.days * blocks_per_day)

    base_unit = get_base_currency_unit(rpc_url)

    block_cache: Dict[int, dict] = {}
    price_cache: Dict[Tuple[str, int], int] = {}
    reserve_cache: Dict[Tuple[str, int], dict] = {}
    balance_cache: Dict[Tuple[str, str, int], int] = {}
    decimals_cache: Dict[str, int] = {}

    debt_decimals = get_token_decimals(rpc_url, args.debt_asset, decimals_cache)

    start_col_price_base = get_asset_price_base(rpc_url, args.collateral_asset, start_block, price_cache)
    start_debt_price_base = get_asset_price_base(rpc_url, args.debt_asset, start_block, price_cache)
    if start_col_price_base == 0 or start_debt_price_base == 0:
        raise RuntimeError("Could not fetch start prices from Aave oracle")

    start_col_price_usd = start_col_price_base / base_unit
    start_debt_price_usd = start_debt_price_base / base_unit

    initial_collateral_tokens = args.initial_collateral
    initial_collateral_usd = initial_collateral_tokens * start_col_price_usd
    initial_debt_usd = initial_collateral_usd * (args.start_ltv_bps / BPS)
    initial_debt_tokens = initial_debt_usd / max(start_debt_price_usd, 1e-9)

    baseline = WorldState("baseline", initial_collateral_tokens, initial_debt_tokens)
    vault = WorldState("vault", initial_collateral_tokens, initial_debt_tokens)

    take_profit_done = False
    stop_loss_done = False
    baseline_last_manual_compound = 0
    vault_last_compound = 0

    daily_rows = []

    for day in range(1, args.days + 1):
        block_number = start_block + (day * blocks_per_day)
        blk = get_block(rpc_url, block_number, block_cache)

        timestamp = parse_hex_int(blk["timestamp"])
        base_fee = parse_hex_int(blk.get("baseFeePerGas", "0x0"))

        col_price_base = get_asset_price_base(rpc_url, args.collateral_asset, block_number, price_cache)
        debt_price_base = get_asset_price_base(rpc_url, args.debt_asset, block_number, price_cache)
        weth_price_base = get_asset_price_base(rpc_url, WETH, block_number, price_cache)

        if col_price_base == 0 or debt_price_base == 0 or weth_price_base == 0:
            continue

        col_price_usd = col_price_base / base_unit
        debt_price_usd = debt_price_base / base_unit
        weth_price_usd = weth_price_base / base_unit

        col_reserve = get_reserve_data(rpc_url, args.collateral_asset, block_number, reserve_cache)
        debt_reserve = get_reserve_data(rpc_url, args.debt_asset, block_number, reserve_cache)

        reserve_liquidity_raw = get_erc20_balance(rpc_url, args.debt_asset, debt_reserve["a_token"], block_number, balance_cache)
        reserve_liquidity_usd = (reserve_liquidity_raw / (10 ** debt_decimals)) * debt_price_usd

        supply_apr = col_reserve["liquidity_rate_apr"]
        borrow_apr = debt_reserve["variable_borrow_rate_apr"]
        liq_threshold_bps = col_reserve["liquidation_threshold_bps"]

        b0 = copy.deepcopy(baseline)
        v0 = copy.deepcopy(vault)
        day_actions: List[str] = []

        accrue_day(baseline, supply_apr, borrow_apr)
        accrue_day(vault, supply_apr, borrow_apr)

        if day == args.leverage_day:
            apply_leverage(
                baseline,
                args.target_leverage,
                col_price_usd,
                debt_price_usd,
                args.baseline_leverage_slippage_bps,
                0,
                gas_cost_usd(args.baseline_leverage_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                day_actions,
            )
            apply_leverage(
                vault,
                args.target_leverage,
                col_price_usd,
                debt_price_usd,
                args.vault_leverage_slippage_bps,
                args.vault_leverage_fee_bps,
                gas_cost_usd(args.vault_leverage_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                day_actions,
            )

        if day == args.debt_swap_day:
            apply_debt_swap(
                baseline,
                col_price_usd,
                debt_price_usd,
                args.baseline_debt_swap_slippage_bps,
                0,
                gas_cost_usd(args.baseline_debt_swap_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                args.baseline_borrow_rate_multiplier_after_swap,
                day_actions,
            )
            apply_debt_swap(
                vault,
                col_price_usd,
                debt_price_usd,
                args.vault_debt_swap_slippage_bps,
                args.vault_debt_swap_fee_bps,
                gas_cost_usd(args.vault_debt_swap_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                args.vault_borrow_rate_multiplier_after_swap,
                day_actions,
            )

        if day - baseline_last_manual_compound >= args.baseline_compound_interval:
            apply_auto_compound(
                baseline,
                args.reward_apr,
                day - baseline_last_manual_compound,
                col_price_usd,
                args.baseline_compound_slippage_bps,
                0,
                gas_cost_usd(args.baseline_compound_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                day_actions,
            )
            baseline_last_manual_compound = day

        if day - vault_last_compound >= args.vault_compound_interval:
            apply_auto_compound(
                vault,
                args.reward_apr,
                day - vault_last_compound,
                col_price_usd,
                args.vault_compound_slippage_bps,
                args.vault_compound_fee_bps,
                gas_cost_usd(args.vault_compound_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                day_actions,
            )
            vault_last_compound = day

        price_ratio = col_price_usd / start_col_price_usd
        if (not stop_loss_done) and price_ratio <= args.stop_loss_price_ratio:
            repay_pct = args.stop_loss_close_bps / BPS
            _, b_debt_usd, _ = world_values(baseline, col_price_usd, debt_price_usd)
            _, v_debt_usd, _ = world_values(vault, col_price_usd, debt_price_usd)

            apply_repay_from_collateral(
                baseline,
                b_debt_usd * repay_pct,
                col_price_usd,
                debt_price_usd,
                args.baseline_stop_loss_slippage_bps,
                0,
                gas_cost_usd(args.baseline_stop_loss_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "stop_loss",
                day_actions,
            )
            apply_repay_from_collateral(
                vault,
                v_debt_usd * repay_pct,
                col_price_usd,
                debt_price_usd,
                args.vault_stop_loss_slippage_bps,
                args.vault_stop_loss_fee_bps,
                gas_cost_usd(args.vault_stop_loss_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "stop_loss",
                day_actions,
            )
            stop_loss_done = True

        if (not take_profit_done) and price_ratio >= args.take_profit_price_ratio:
            repay_pct = args.take_profit_close_bps / BPS
            _, b_debt_usd, _ = world_values(baseline, col_price_usd, debt_price_usd)
            _, v_debt_usd, _ = world_values(vault, col_price_usd, debt_price_usd)

            apply_repay_from_collateral(
                baseline,
                b_debt_usd * repay_pct,
                col_price_usd,
                debt_price_usd,
                args.baseline_take_profit_slippage_bps,
                0,
                gas_cost_usd(args.baseline_take_profit_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "take_profit",
                day_actions,
            )
            apply_repay_from_collateral(
                vault,
                v_debt_usd * repay_pct,
                col_price_usd,
                debt_price_usd,
                args.vault_take_profit_slippage_bps,
                args.vault_take_profit_fee_bps,
                gas_cost_usd(args.vault_take_profit_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "take_profit",
                day_actions,
            )
            take_profit_done = True

        b_coll_usd, b_debt_usd, _ = world_values(baseline, col_price_usd, debt_price_usd)
        b_hf = compute_hf(b_coll_usd, b_debt_usd, liq_threshold_bps)
        if b_hf < 1.0:
            apply_liquidation(
                baseline,
                args.baseline_liq_close_factor_bps,
                args.baseline_liquidation_penalty_bps,
                args.baseline_liquidation_slippage_bps,
                gas_cost_usd(args.baseline_liquidation_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                col_price_usd,
                debt_price_usd,
                day_actions,
            )
        elif (day % args.baseline_manual_check_interval_days == 0) and (b_hf < args.baseline_manual_trigger_hf):
            apply_deleverage_to_target_hf(
                baseline,
                args.baseline_manual_target_hf,
                liq_threshold_bps,
                col_price_usd,
                debt_price_usd,
                args.baseline_manual_deleverage_slippage_bps,
                0,
                gas_cost_usd(args.baseline_manual_deleverage_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "manual_deleverage",
                day_actions,
            )

        v_coll_usd, v_debt_usd, _ = world_values(vault, col_price_usd, debt_price_usd)
        v_hf = compute_hf(v_coll_usd, v_debt_usd, liq_threshold_bps)
        if v_hf < args.vault_trigger_hf:
            apply_deleverage_to_target_hf(
                vault,
                args.vault_target_hf,
                liq_threshold_bps,
                col_price_usd,
                debt_price_usd,
                args.vault_protection_slippage_bps,
                args.vault_protection_fee_bps,
                gas_cost_usd(args.vault_protection_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "protection",
                day_actions,
            )

        b_coll_usd, b_debt_usd, b_equity = world_values(baseline, col_price_usd, debt_price_usd)
        v_coll_usd, v_debt_usd, v_equity = world_values(vault, col_price_usd, debt_price_usd)
        b_hf = compute_hf(b_coll_usd, b_debt_usd, liq_threshold_bps)
        v_hf = compute_hf(v_coll_usd, v_debt_usd, liq_threshold_bps)

        day_baseline_gas = baseline.gas_usd - b0.gas_usd
        day_baseline_slippage = baseline.slippage_usd - b0.slippage_usd
        day_baseline_fee = baseline.fee_usd - b0.fee_usd
        day_baseline_penalty = baseline.penalty_usd - b0.penalty_usd

        day_vault_gas = vault.gas_usd - v0.gas_usd
        day_vault_slippage = vault.slippage_usd - v0.slippage_usd
        day_vault_fee = vault.fee_usd - v0.fee_usd
        day_vault_penalty = vault.penalty_usd - v0.penalty_usd

        day_penalty_avoided = day_baseline_penalty - day_vault_penalty
        day_gas_saved = day_baseline_gas - day_vault_gas
        day_slippage_saved = day_baseline_slippage - day_vault_slippage
        day_net_gain = day_penalty_avoided + day_gas_saved + day_slippage_saved - day_vault_fee

        daily_rows.append(
            {
                "day": day,
                "block_number": block_number,
                "timestamp": timestamp,
                "prices": {
                    "collateral_price_usd_6": to_usd6(col_price_usd),
                    "debt_price_usd_6": to_usd6(debt_price_usd),
                    "weth_price_usd_6": to_usd6(weth_price_usd),
                },
                "reserve": {
                    "liquidity_rate_apr_bps": int(round(supply_apr * 10000)),
                    "borrow_rate_apr_bps": int(round(borrow_apr * 10000)),
                    "liquidation_threshold_bps": liq_threshold_bps,
                    "debt_reserve_liquidity_usd_6": to_usd6(reserve_liquidity_usd),
                },
                "baseline": {
                    "hf_1e18": int(1e18 * (b_hf if math.isfinite(b_hf) else 10**9)),
                    "liquidation_risk_bps": int(round(risk_score(b_hf) * 10000)),
                    "collateral_usd_6": to_usd6(b_coll_usd),
                    "debt_usd_6": to_usd6(b_debt_usd),
                    "equity_usd_6": to_usd6(b_equity),
                    "gas_usd_6": to_usd6(day_baseline_gas),
                    "slippage_usd_6": to_usd6(day_baseline_slippage),
                    "fee_usd_6": to_usd6(day_baseline_fee),
                    "penalty_usd_6": to_usd6(day_baseline_penalty),
                },
                "vault": {
                    "hf_1e18": int(1e18 * (v_hf if math.isfinite(v_hf) else 10**9)),
                    "liquidation_risk_bps": int(round(risk_score(v_hf) * 10000)),
                    "collateral_usd_6": to_usd6(v_coll_usd),
                    "debt_usd_6": to_usd6(v_debt_usd),
                    "equity_usd_6": to_usd6(v_equity),
                    "gas_usd_6": to_usd6(day_vault_gas),
                    "slippage_usd_6": to_usd6(day_vault_slippage),
                    "fee_usd_6": to_usd6(day_vault_fee),
                    "penalty_usd_6": to_usd6(day_vault_penalty),
                },
                "delta": {
                    "penalty_avoided_usd_6": to_usd6(day_penalty_avoided),
                    "gas_saved_usd_6": to_usd6(day_gas_saved),
                    "slippage_saved_usd_6": to_usd6(day_slippage_saved),
                    "net_gain_usd_6": to_usd6(day_net_gain),
                },
                "actions": day_actions,
            }
        )

    if not daily_rows:
        raise RuntimeError("No daily rows generated")

    last_prices = daily_rows[-1]["prices"]
    last_col_price = last_prices["collateral_price_usd_6"] / 1_000_000
    last_debt_price = last_prices["debt_price_usd_6"] / 1_000_000

    _, _, baseline_end_equity = world_values(baseline, last_col_price, last_debt_price)
    _, _, vault_end_equity = world_values(vault, last_col_price, last_debt_price)

    penalty_avoided = baseline.penalty_usd - vault.penalty_usd
    gas_saved = baseline.gas_usd - vault.gas_usd
    slippage_saved = baseline.slippage_usd - vault.slippage_usd
    net_gain_formula = penalty_avoided + gas_saved + slippage_saved - vault.fee_usd
    equity_gain_vs_baseline = vault_end_equity - baseline_end_equity

    baseline_total_cost = baseline.gas_usd + baseline.slippage_usd + baseline.penalty_usd
    vault_total_cost = vault.gas_usd + vault.slippage_usd + vault.fee_usd + vault.penalty_usd

    result = {
        "days": args.days,
        "start_block": start_block,
        "end_block": start_block + (args.days * blocks_per_day),
        "assumptions": {
            "collateral_asset": args.collateral_asset,
            "debt_asset": args.debt_asset,
            "initial_collateral_tokens": args.initial_collateral,
            "start_ltv_bps": args.start_ltv_bps,
            "target_leverage": args.target_leverage,
            "vault_trigger_hf_1e18": int(args.vault_trigger_hf * 1e18),
            "vault_target_hf_1e18": int(args.vault_target_hf * 1e18),
        },
        "summary": {
            "baseline_total_cost_usd_6": to_usd6(baseline_total_cost),
            "vault_total_cost_usd_6": to_usd6(vault_total_cost),
            "penalty_avoided_usd_6": to_usd6(penalty_avoided),
            "gas_saved_usd_6": to_usd6(gas_saved),
            "slippage_saved_usd_6": to_usd6(slippage_saved),
            "vault_fees_usd_6": to_usd6(vault.fee_usd),
            "net_gain_formula_usd_6": to_usd6(net_gain_formula),
            "equity_gain_vs_baseline_usd_6": to_usd6(equity_gain_vs_baseline),
            "baseline_liquidations": baseline.liquidations,
            "vault_liquidations": vault.liquidations,
            "baseline_end_equity_usd_6": to_usd6(baseline_end_equity),
            "vault_end_equity_usd_6": to_usd6(vault_end_equity),
            "baseline_actions": baseline.actions,
            "vault_actions": vault.actions,
        },
        "daily": daily_rows,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    print(json.dumps({
        "ok": True,
        "output": args.output,
        "days": args.days,
        "baseline_total_cost_usd_6": result["summary"]["baseline_total_cost_usd_6"],
        "vault_total_cost_usd_6": result["summary"]["vault_total_cost_usd_6"],
        "penalty_avoided_usd_6": result["summary"]["penalty_avoided_usd_6"],
        "gas_saved_usd_6": result["summary"]["gas_saved_usd_6"],
        "slippage_saved_usd_6": result["summary"]["slippage_saved_usd_6"],
        "net_gain_formula_usd_6": result["summary"]["net_gain_formula_usd_6"],
        "baseline_liquidations": result["summary"]["baseline_liquidations"],
        "vault_liquidations": result["summary"]["vault_liquidations"],
    }))


def main():
    parser = argparse.ArgumentParser(description="30-day parallel worlds simulation (Baseline vs SmartVault)")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--blocks-per-day", type=int, default=7200)
    parser.add_argument("--output", type=str, default="script/data/parallel_worlds_30d.json")

    parser.add_argument("--collateral-asset", type=str, default=WETH)
    parser.add_argument("--debt-asset", type=str, default=USDC)
    parser.add_argument("--initial-collateral", type=float, default=25.0)
    parser.add_argument("--start-ltv-bps", type=float, default=7300.0)

    parser.add_argument("--leverage-day", type=int, default=1)
    parser.add_argument("--target-leverage", type=float, default=2.20)
    parser.add_argument("--debt-swap-day", type=int, default=10)

    parser.add_argument("--reward-apr", type=float, default=0.02)
    parser.add_argument("--baseline-compound-interval", type=int, default=14)
    parser.add_argument("--vault-compound-interval", type=int, default=7)

    parser.add_argument("--stop-loss-price-ratio", type=float, default=0.90)
    parser.add_argument("--take-profit-price-ratio", type=float, default=1.15)
    parser.add_argument("--stop-loss-close-bps", type=float, default=3500.0)
    parser.add_argument("--take-profit-close-bps", type=float, default=2000.0)

    parser.add_argument("--vault-trigger-hf", type=float, default=1.05)
    parser.add_argument("--vault-target-hf", type=float, default=1.20)
    parser.add_argument("--baseline-manual-trigger-hf", type=float, default=1.03)
    parser.add_argument("--baseline-manual-target-hf", type=float, default=1.12)
    parser.add_argument("--baseline-manual-check-interval-days", type=int, default=3)

    parser.add_argument("--priority-fee-gwei", type=float, default=1.5)

    parser.add_argument("--baseline-leverage-gas", type=int, default=620000)
    parser.add_argument("--vault-leverage-gas", type=int, default=360000)
    parser.add_argument("--baseline-debt-swap-gas", type=int, default=520000)
    parser.add_argument("--vault-debt-swap-gas", type=int, default=290000)
    parser.add_argument("--baseline-compound-gas", type=int, default=280000)
    parser.add_argument("--vault-compound-gas", type=int, default=170000)
    parser.add_argument("--baseline-stop-loss-gas", type=int, default=420000)
    parser.add_argument("--vault-stop-loss-gas", type=int, default=250000)
    parser.add_argument("--baseline-take-profit-gas", type=int, default=410000)
    parser.add_argument("--vault-take-profit-gas", type=int, default=245000)
    parser.add_argument("--baseline-manual-deleverage-gas", type=int, default=430000)
    parser.add_argument("--vault-protection-gas", type=int, default=240000)
    parser.add_argument("--baseline-liquidation-gas", type=int, default=390000)

    parser.add_argument("--baseline-leverage-slippage-bps", type=float, default=65.0)
    parser.add_argument("--vault-leverage-slippage-bps", type=float, default=28.0)
    parser.add_argument("--vault-leverage-fee-bps", type=float, default=10.0)

    parser.add_argument("--baseline-debt-swap-slippage-bps", type=float, default=28.0)
    parser.add_argument("--vault-debt-swap-slippage-bps", type=float, default=12.0)
    parser.add_argument("--vault-debt-swap-fee-bps", type=float, default=20.0)
    parser.add_argument("--baseline-borrow-rate-multiplier-after-swap", type=float, default=0.92)
    parser.add_argument("--vault-borrow-rate-multiplier-after-swap", type=float, default=0.88)

    parser.add_argument("--baseline-compound-slippage-bps", type=float, default=40.0)
    parser.add_argument("--vault-compound-slippage-bps", type=float, default=18.0)
    parser.add_argument("--vault-compound-fee-bps", type=float, default=10.0)

    parser.add_argument("--baseline-stop-loss-slippage-bps", type=float, default=70.0)
    parser.add_argument("--vault-stop-loss-slippage-bps", type=float, default=30.0)
    parser.add_argument("--vault-stop-loss-fee-bps", type=float, default=30.0)

    parser.add_argument("--baseline-take-profit-slippage-bps", type=float, default=60.0)
    parser.add_argument("--vault-take-profit-slippage-bps", type=float, default=26.0)
    parser.add_argument("--vault-take-profit-fee-bps", type=float, default=30.0)

    parser.add_argument("--baseline-manual-deleverage-slippage-bps", type=float, default=65.0)
    parser.add_argument("--vault-protection-slippage-bps", type=float, default=30.0)
    parser.add_argument("--vault-protection-fee-bps", type=float, default=50.0)

    parser.add_argument("--baseline-liq-close-factor-bps", type=int, default=5000)
    parser.add_argument("--baseline-liquidation-penalty-bps", type=float, default=500.0)
    parser.add_argument("--baseline-liquidation-slippage-bps", type=float, default=200.0)

    args = parser.parse_args()
    args.priority_fee_wei = int(args.priority_fee_gwei * 1e9)

    try:
        run_simulation(args)
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
