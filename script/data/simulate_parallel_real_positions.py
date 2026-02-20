
#!/usr/bin/env python3
import argparse
import json
import math
import os
import sys
import time
from typing import Any, Dict, List, Tuple

from simulate_30d_parallel_worlds import (
    WETH,
    WorldState,
    accrue_day,
    apply_auto_compound,
    apply_debt_swap,
    apply_deleverage_to_target_hf,
    apply_leverage,
    apply_liquidation,
    apply_repay_from_collateral,
    compute_hf,
    gas_cost_usd,
    get_asset_price_base,
    get_base_currency_unit,
    get_block,
    get_erc20_balance,
    get_reserve_data,
    get_token_decimals,
    parse_hex_int,
    risk_score,
    rpc_call,
    to_usd6,
    world_values,
    BPS,
)


def simulate_position(
    position: Dict[str, Any],
    args,
    rpc_url: str,
    latest_block: int,
    base_unit: int,
    shared: Dict[str, Dict],
) -> Dict[str, Any]:
    pos_id = position["id"]
    collateral_asset = position["collateral_asset"]
    debt_asset = position["debt_asset"]

    start_block = int(position["seed_block"])
    if start_block + args.blocks_per_day > latest_block:
        return {"skip": True, "reason": "position_too_recent", "position_id": pos_id}

    max_days = min(args.days, (latest_block - start_block) // args.blocks_per_day)
    if max_days < args.min_days_per_position:
        return {"skip": True, "reason": "insufficient_days", "position_id": pos_id}

    col_dec = get_token_decimals(rpc_url, collateral_asset, shared["decimals"])
    debt_dec = get_token_decimals(rpc_url, debt_asset, shared["decimals"])

    start_col_price_base = get_asset_price_base(rpc_url, collateral_asset, start_block, shared["prices"])
    start_debt_price_base = get_asset_price_base(rpc_url, debt_asset, start_block, shared["prices"])
    if start_col_price_base == 0 or start_debt_price_base == 0:
        return {"skip": True, "reason": "missing_start_prices", "position_id": pos_id}

    start_col_price_usd = start_col_price_base / base_unit

    baseline = WorldState("baseline", float(position["collateral_tokens"]), float(position["debt_tokens"]))
    vault = WorldState("vault", float(position["collateral_tokens"]), float(position["debt_tokens"]))

    take_profit_done = False
    stop_loss_done = False
    baseline_last_compound = 0
    vault_last_compound = 0

    day_rows = []

    for day in range(1, max_days + 1):
        block_number = start_block + (day * args.blocks_per_day)
        blk = get_block(rpc_url, block_number, shared["blocks"])
        timestamp = parse_hex_int(blk["timestamp"])
        base_fee = parse_hex_int(blk.get("baseFeePerGas", "0x0"))

        col_price_base = get_asset_price_base(rpc_url, collateral_asset, block_number, shared["prices"])
        debt_price_base = get_asset_price_base(rpc_url, debt_asset, block_number, shared["prices"])
        weth_price_base = get_asset_price_base(rpc_url, WETH, block_number, shared["prices"])
        if col_price_base == 0 or debt_price_base == 0 or weth_price_base == 0:
            continue

        col_price_usd = col_price_base / base_unit
        debt_price_usd = debt_price_base / base_unit
        weth_price_usd = weth_price_base / base_unit

        col_reserve = get_reserve_data(rpc_url, collateral_asset, block_number, shared["reserves"])
        debt_reserve = get_reserve_data(rpc_url, debt_asset, block_number, shared["reserves"])

        reserve_liquidity_raw = get_erc20_balance(
            rpc_url,
            debt_asset,
            debt_reserve["a_token"],
            block_number,
            shared["balances"],
        )
        reserve_liquidity_usd = (reserve_liquidity_raw / (10 ** debt_dec)) * debt_price_usd

        supply_apr = col_reserve["liquidity_rate_apr"]
        borrow_apr = debt_reserve["variable_borrow_rate_apr"]
        liq_threshold_bps = col_reserve["liquidation_threshold_bps"]

        b0_gas, b0_slip, b0_fee, b0_penalty = baseline.gas_usd, baseline.slippage_usd, baseline.fee_usd, baseline.penalty_usd
        v0_gas, v0_slip, v0_fee, v0_penalty = vault.gas_usd, vault.slippage_usd, vault.fee_usd, vault.penalty_usd

        actions = []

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
                actions,
            )
            apply_leverage(
                vault,
                args.target_leverage,
                col_price_usd,
                debt_price_usd,
                args.vault_leverage_slippage_bps,
                args.vault_leverage_fee_bps,
                gas_cost_usd(args.vault_leverage_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                actions,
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
                actions,
            )
            apply_debt_swap(
                vault,
                col_price_usd,
                debt_price_usd,
                args.vault_debt_swap_slippage_bps,
                args.vault_debt_swap_fee_bps,
                gas_cost_usd(args.vault_debt_swap_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                args.vault_borrow_rate_multiplier_after_swap,
                actions,
            )

        if day - baseline_last_compound >= args.baseline_compound_interval:
            apply_auto_compound(
                baseline,
                args.reward_apr,
                day - baseline_last_compound,
                col_price_usd,
                args.baseline_compound_slippage_bps,
                0,
                gas_cost_usd(args.baseline_compound_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                actions,
            )
            baseline_last_compound = day

        if day - vault_last_compound >= args.vault_compound_interval:
            apply_auto_compound(
                vault,
                args.reward_apr,
                day - vault_last_compound,
                col_price_usd,
                args.vault_compound_slippage_bps,
                args.vault_compound_fee_bps,
                gas_cost_usd(args.vault_compound_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                actions,
            )
            vault_last_compound = day

        price_ratio = col_price_usd / start_col_price_usd
        if (not stop_loss_done) and price_ratio <= args.stop_loss_price_ratio:
            pct = args.stop_loss_close_bps / BPS
            _, b_debt_usd, _ = world_values(baseline, col_price_usd, debt_price_usd)
            _, v_debt_usd, _ = world_values(vault, col_price_usd, debt_price_usd)

            apply_repay_from_collateral(
                baseline,
                b_debt_usd * pct,
                col_price_usd,
                debt_price_usd,
                args.baseline_stop_loss_slippage_bps,
                0,
                gas_cost_usd(args.baseline_stop_loss_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "stop_loss",
                actions,
            )
            apply_repay_from_collateral(
                vault,
                v_debt_usd * pct,
                col_price_usd,
                debt_price_usd,
                args.vault_stop_loss_slippage_bps,
                args.vault_stop_loss_fee_bps,
                gas_cost_usd(args.vault_stop_loss_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "stop_loss",
                actions,
            )
            stop_loss_done = True

        if (not take_profit_done) and price_ratio >= args.take_profit_price_ratio:
            pct = args.take_profit_close_bps / BPS
            _, b_debt_usd, _ = world_values(baseline, col_price_usd, debt_price_usd)
            _, v_debt_usd, _ = world_values(vault, col_price_usd, debt_price_usd)

            apply_repay_from_collateral(
                baseline,
                b_debt_usd * pct,
                col_price_usd,
                debt_price_usd,
                args.baseline_take_profit_slippage_bps,
                0,
                gas_cost_usd(args.baseline_take_profit_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "take_profit",
                actions,
            )
            apply_repay_from_collateral(
                vault,
                v_debt_usd * pct,
                col_price_usd,
                debt_price_usd,
                args.vault_take_profit_slippage_bps,
                args.vault_take_profit_fee_bps,
                gas_cost_usd(args.vault_take_profit_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                "take_profit",
                actions,
            )
            take_profit_done = True

        b_col_usd, b_debt_usd, _ = world_values(baseline, col_price_usd, debt_price_usd)
        b_hf = compute_hf(b_col_usd, b_debt_usd, liq_threshold_bps)
        if b_hf < 1.0:
            apply_liquidation(
                baseline,
                args.baseline_liq_close_factor_bps,
                args.baseline_liquidation_penalty_bps,
                args.baseline_liquidation_slippage_bps,
                gas_cost_usd(args.baseline_liquidation_gas, base_fee, args.priority_fee_wei, weth_price_usd),
                col_price_usd,
                debt_price_usd,
                actions,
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
                actions,
            )

        v_col_usd, v_debt_usd, _ = world_values(vault, col_price_usd, debt_price_usd)
        v_hf = compute_hf(v_col_usd, v_debt_usd, liq_threshold_bps)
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
                actions,
            )

        b_col_usd, b_debt_usd, b_eq = world_values(baseline, col_price_usd, debt_price_usd)
        v_col_usd, v_debt_usd, v_eq = world_values(vault, col_price_usd, debt_price_usd)
        b_hf = compute_hf(b_col_usd, b_debt_usd, liq_threshold_bps)
        v_hf = compute_hf(v_col_usd, v_debt_usd, liq_threshold_bps)

        day_b_gas = baseline.gas_usd - b0_gas
        day_b_slip = baseline.slippage_usd - b0_slip
        day_b_fee = baseline.fee_usd - b0_fee
        day_b_pen = baseline.penalty_usd - b0_penalty

        day_v_gas = vault.gas_usd - v0_gas
        day_v_slip = vault.slippage_usd - v0_slip
        day_v_fee = vault.fee_usd - v0_fee
        day_v_pen = vault.penalty_usd - v0_penalty

        day_penalty_avoided = day_b_pen - day_v_pen
        day_gas_saved = day_b_gas - day_v_gas
        day_slippage_saved = day_b_slip - day_v_slip
        day_net_gain = day_penalty_avoided + day_gas_saved + day_slippage_saved - day_v_fee

        day_rows.append(
            {
                "position_id": pos_id,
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
                    "gas_usd_6": to_usd6(day_b_gas),
                    "slippage_usd_6": to_usd6(day_b_slip),
                    "fee_usd_6": to_usd6(day_b_fee),
                    "penalty_usd_6": to_usd6(day_b_pen),
                    "equity_usd_6": to_usd6(b_eq),
                },
                "vault": {
                    "hf_1e18": int(1e18 * (v_hf if math.isfinite(v_hf) else 10**9)),
                    "liquidation_risk_bps": int(round(risk_score(v_hf) * 10000)),
                    "gas_usd_6": to_usd6(day_v_gas),
                    "slippage_usd_6": to_usd6(day_v_slip),
                    "fee_usd_6": to_usd6(day_v_fee),
                    "penalty_usd_6": to_usd6(day_v_pen),
                    "equity_usd_6": to_usd6(v_eq),
                },
                "delta": {
                    "penalty_avoided_usd_6": to_usd6(day_penalty_avoided),
                    "gas_saved_usd_6": to_usd6(day_gas_saved),
                    "slippage_saved_usd_6": to_usd6(day_slippage_saved),
                    "net_gain_usd_6": to_usd6(day_net_gain),
                },
                "actions": actions,
            }
        )

    if not day_rows:
        return {"skip": True, "reason": "no_day_rows", "position_id": pos_id}

    final_row = day_rows[-1]
    baseline_total_cost = baseline.gas_usd + baseline.slippage_usd + baseline.penalty_usd
    vault_total_cost = vault.gas_usd + vault.slippage_usd + vault.fee_usd + vault.penalty_usd

    penalty_avoided = baseline.penalty_usd - vault.penalty_usd
    gas_saved = baseline.gas_usd - vault.gas_usd
    slippage_saved = baseline.slippage_usd - vault.slippage_usd
    net_gain = penalty_avoided + gas_saved + slippage_saved - vault.fee_usd
    equity_gain = (
        final_row["vault"]["equity_usd_6"] - final_row["baseline"]["equity_usd_6"]
    ) / 1_000_000

    return {
        "skip": False,
        "position_id": pos_id,
        "user": position["user"],
        "collateral_asset": collateral_asset,
        "debt_asset": debt_asset,
        "seed_block": start_block,
        "simulated_days": len(day_rows),
        "daily": day_rows,
        "summary_float": {
            "baseline_total_cost": baseline_total_cost,
            "vault_total_cost": vault_total_cost,
            "penalty_avoided": penalty_avoided,
            "gas_saved": gas_saved,
            "slippage_saved": slippage_saved,
            "vault_fees": vault.fee_usd,
            "net_gain": net_gain,
            "equity_gain": equity_gain,
            "baseline_liquidations": baseline.liquidations,
            "vault_liquidations": vault.liquidations,
        },
    }

def run(args):
    rpc_url = args.rpc_url.strip() or os.getenv("MAINNET_RPC_URL", "").strip()
    if not rpc_url:
        raise RuntimeError("RPC URL is required (--rpc-url or MAINNET_RPC_URL)")

    with open(args.positions_file, "r", encoding="utf-8") as f:
        positions_payload = json.load(f)

    positions = positions_payload.get("positions", [])
    if not positions:
        raise RuntimeError("No positions found in positions file")

    latest_block = parse_hex_int(rpc_call(rpc_url, "eth_blockNumber", []))
    base_unit = get_base_currency_unit(rpc_url)

    shared = {
        "blocks": {},
        "prices": {},
        "reserves": {},
        "balances": {},
        "decimals": {},
    }

    start = max(args.start_index, 0)
    if args.max_positions > 0:
        selected = positions[start : start + args.max_positions]
    else:
        selected = positions[start:]

    if not selected:
        raise RuntimeError("No positions selected for simulation (check --start-index/--max-positions)")

    position_results = []
    skipped = []
    agg_by_day: Dict[int, Dict[str, float]] = {}

    for p in selected:
        sim = simulate_position(p, args, rpc_url, latest_block, base_unit, shared)
        if sim.get("skip"):
            skipped.append({"position_id": sim.get("position_id"), "reason": sim.get("reason")})
            continue

        position_results.append(sim)

        for row in sim["daily"]:
            d = int(row["day"])
            if d not in agg_by_day:
                agg_by_day[d] = {
                    "active_positions": 0,
                    "baseline_gas": 0.0,
                    "baseline_slippage": 0.0,
                    "baseline_penalty": 0.0,
                    "vault_gas": 0.0,
                    "vault_slippage": 0.0,
                    "vault_fee": 0.0,
                    "vault_penalty": 0.0,
                    "penalty_avoided": 0.0,
                    "gas_saved": 0.0,
                    "slippage_saved": 0.0,
                    "net_gain": 0.0,
                }

            agg = agg_by_day[d]
            agg["active_positions"] += 1
            agg["baseline_gas"] += row["baseline"]["gas_usd_6"] / 1_000_000
            agg["baseline_slippage"] += row["baseline"]["slippage_usd_6"] / 1_000_000
            agg["baseline_penalty"] += row["baseline"]["penalty_usd_6"] / 1_000_000
            agg["vault_gas"] += row["vault"]["gas_usd_6"] / 1_000_000
            agg["vault_slippage"] += row["vault"]["slippage_usd_6"] / 1_000_000
            agg["vault_fee"] += row["vault"]["fee_usd_6"] / 1_000_000
            agg["vault_penalty"] += row["vault"]["penalty_usd_6"] / 1_000_000
            agg["penalty_avoided"] += row["delta"]["penalty_avoided_usd_6"] / 1_000_000
            agg["gas_saved"] += row["delta"]["gas_saved_usd_6"] / 1_000_000
            agg["slippage_saved"] += row["delta"]["slippage_saved_usd_6"] / 1_000_000
            agg["net_gain"] += row["delta"]["net_gain_usd_6"] / 1_000_000

    if not position_results:
        raise RuntimeError("No positions simulated successfully")

    baseline_total_cost = 0.0
    vault_total_cost = 0.0
    penalty_avoided = 0.0
    gas_saved = 0.0
    slippage_saved = 0.0
    vault_fees = 0.0
    net_gain = 0.0
    equity_gain = 0.0
    baseline_liquidations = 0
    vault_liquidations = 0

    positions_output = []
    for pr in position_results:
        s = pr["summary_float"]
        baseline_total_cost += s["baseline_total_cost"]
        vault_total_cost += s["vault_total_cost"]
        penalty_avoided += s["penalty_avoided"]
        gas_saved += s["gas_saved"]
        slippage_saved += s["slippage_saved"]
        vault_fees += s["vault_fees"]
        net_gain += s["net_gain"]
        equity_gain += s["equity_gain"]
        baseline_liquidations += int(s["baseline_liquidations"])
        vault_liquidations += int(s["vault_liquidations"])

        positions_output.append(
            {
                "position_id": pr["position_id"],
                "user": pr["user"],
                "collateral_asset": pr["collateral_asset"],
                "debt_asset": pr["debt_asset"],
                "seed_block": pr["seed_block"],
                "simulated_days": pr["simulated_days"],
                "summary": {
                    "baseline_total_cost_usd_6": to_usd6(s["baseline_total_cost"]),
                    "vault_total_cost_usd_6": to_usd6(s["vault_total_cost"]),
                    "penalty_avoided_usd_6": to_usd6(s["penalty_avoided"]),
                    "gas_saved_usd_6": to_usd6(s["gas_saved"]),
                    "slippage_saved_usd_6": to_usd6(s["slippage_saved"]),
                    "vault_fees_usd_6": to_usd6(s["vault_fees"]),
                    "net_gain_usd_6": to_usd6(s["net_gain"]),
                    "equity_gain_usd_6": to_usd6(s["equity_gain"]),
                    "baseline_liquidations": int(s["baseline_liquidations"]),
                    "vault_liquidations": int(s["vault_liquidations"]),
                },
            }
        )

    daily_agg_output = []
    for day in sorted(agg_by_day.keys()):
        a = agg_by_day[day]
        daily_agg_output.append(
            {
                "day": day,
                "active_positions": int(a["active_positions"]),
                "baseline_gas_usd_6": to_usd6(a["baseline_gas"]),
                "baseline_slippage_usd_6": to_usd6(a["baseline_slippage"]),
                "baseline_penalty_usd_6": to_usd6(a["baseline_penalty"]),
                "vault_gas_usd_6": to_usd6(a["vault_gas"]),
                "vault_slippage_usd_6": to_usd6(a["vault_slippage"]),
                "vault_fee_usd_6": to_usd6(a["vault_fee"]),
                "vault_penalty_usd_6": to_usd6(a["vault_penalty"]),
                "penalty_avoided_usd_6": to_usd6(a["penalty_avoided"]),
                "gas_saved_usd_6": to_usd6(a["gas_saved"]),
                "slippage_saved_usd_6": to_usd6(a["slippage_saved"]),
                "net_gain_usd_6": to_usd6(a["net_gain"]),
            }
        )

    start_block_min = min(int(p["seed_block"]) for p in positions_output)
    end_block_max = max(int(p["seed_block"]) + (args.days * args.blocks_per_day) for p in positions_output)

    result = {
        "source_positions": positions_payload.get("source", "unknown"),
        "days": args.days,
        "positions_start_index": start,
        "positions_requested": len(selected),
        "positions_simulated": len(position_results),
        "positions_skipped": skipped,
        "start_block_min": start_block_min,
        "end_block_max": min(end_block_max, latest_block),
        "summary": {
            "baseline_total_cost_usd_6": to_usd6(baseline_total_cost),
            "vault_total_cost_usd_6": to_usd6(vault_total_cost),
            "penalty_avoided_usd_6": to_usd6(penalty_avoided),
            "gas_saved_usd_6": to_usd6(gas_saved),
            "slippage_saved_usd_6": to_usd6(slippage_saved),
            "vault_fees_usd_6": to_usd6(vault_fees),
            "net_gain_formula_usd_6": to_usd6(net_gain),
            "equity_gain_vs_baseline_usd_6": to_usd6(equity_gain),
            "baseline_liquidations": baseline_liquidations,
            "vault_liquidations": vault_liquidations,
        },
        "daily_aggregate": daily_agg_output,
        "positions": positions_output,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    print(
        json.dumps(
            {
                "ok": True,
                "output": args.output,
                "positions_simulated": len(position_results),
                "baseline_total_cost_usd_6": result["summary"]["baseline_total_cost_usd_6"],
                "vault_total_cost_usd_6": result["summary"]["vault_total_cost_usd_6"],
                "net_gain_formula_usd_6": result["summary"]["net_gain_formula_usd_6"],
                "baseline_liquidations": baseline_liquidations,
                "vault_liquidations": vault_liquidations,
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description="Simulate 30-day parallel worlds over multiple real user positions")
    parser.add_argument("--positions-file", type=str, default="script/data/real_positions.json")
    parser.add_argument("--output", type=str, default="script/data/parallel_real_positions_30d.json")
    parser.add_argument("--rpc-url", type=str, default="")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--blocks-per-day", type=int, default=7200)
    parser.add_argument("--start-index", type=int, default=0)
    parser.add_argument("--max-positions", type=int, default=8)
    parser.add_argument("--min-days-per-position", type=int, default=7)

    parser.add_argument("--leverage-day", type=int, default=1)
    parser.add_argument("--target-leverage", type=float, default=2.2)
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
        run(args)
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
