#!/usr/bin/env python3
import argparse
import json
import os
import sys
import time
from typing import Dict, List, Optional, Tuple

from fetch_historical_liquidations import (
    AAVE_V3_POOL,
    base_currency_unit,
    fetch_from_etherscan,
    fetch_from_rpc,
    fetch_from_subgraph,
    parse_hex_int,
    rpc_call,
    token_decimals,
)

GET_USER_ACCOUNT_DATA_SELECTOR = "0xbf92857c"
GET_ASSET_PRICE_SELECTOR = "0xb3596f07"
AAVE_V3_ORACLE = "0x54586bE62E3c3580375aE3723C145253060Ca0C2"


def encode_address_call(selector: str, address: str) -> str:
    clean = address.lower().replace("0x", "")
    return selector + ("0" * 24) + clean


def decode_words(data_hex: str) -> List[int]:
    raw = data_hex[2:] if data_hex.startswith("0x") else data_hex
    if len(raw) % 64 != 0:
        raise RuntimeError("Invalid ABI encoding")
    return [int(raw[i:i + 64], 16) for i in range(0, len(raw), 64)]


def user_account_data_at_block(rpc_url: str, user: str, block_number: int):
    calldata = encode_address_call(GET_USER_ACCOUNT_DATA_SELECTOR, user)
    result = rpc_call(rpc_url, "eth_call", [{"to": AAVE_V3_POOL, "data": calldata}, hex(block_number)])
    words = decode_words(result)
    if len(words) < 6:
        return None
    return {
        "totalCollateralBase": words[0],
        "totalDebtBase": words[1],
        "availableBorrowsBase": words[2],
        "currentLiquidationThreshold": words[3],
        "ltv": words[4],
        "healthFactor": words[5],
    }


def asset_price_base_at_block(rpc_url: str, asset: str, block_number: int, cache: Dict[Tuple[str, int], int]) -> int:
    key = (asset.lower(), block_number)
    if key in cache:
        return cache[key]

    calldata = encode_address_call(GET_ASSET_PRICE_SELECTOR, asset)
    result = rpc_call(rpc_url, "eth_call", [{"to": AAVE_V3_ORACLE, "data": calldata}, hex(block_number)])
    value = int(result, 16) if result and result != "0x" else 0
    cache[key] = value
    return value


def block_timestamp(rpc_url: str, block_number: int, cache: Dict[int, int]) -> int:
    if block_number in cache:
        return cache[block_number]
    blk = rpc_call(rpc_url, "eth_getBlockByNumber", [hex(block_number), False])
    ts = parse_hex_int(blk["timestamp"])
    cache[block_number] = ts
    return ts


def select_event_payload(rpc_url: str, days: int, max_positions: int):
    source = None
    payload = None
    # Fetch a wide candidate set, then filter/unique locally.
    candidate_events = max(max_positions * 100, 500)

    try:
        payload = fetch_from_subgraph(days)
        if payload is not None:
            source = "subgraph"
    except Exception:
        payload = None

    if payload is None:
        try:
            payload = fetch_from_etherscan(rpc_url, days, candidate_events)
            if payload is not None:
                source = "etherscan_logs"
        except Exception:
            payload = None

    if payload is None:
        payload = fetch_from_rpc(rpc_url, days, candidate_events)
        source = "rpc_logs"

    return source, payload


def build_positions(
    rpc_url: str,
    events: List[dict],
    max_positions: int,
    min_position_age_days: int,
):
    dec_cache: Dict[str, int] = {}
    ts_cache: Dict[int, int] = {}
    price_cache: Dict[Tuple[str, int], int] = {}

    base_unit = base_currency_unit(rpc_url)
    latest_block = parse_hex_int(rpc_call(rpc_url, "eth_blockNumber", []))
    min_age_blocks = max(min_position_age_days, 0) * 7200
    max_seed_block = latest_block - min_age_blocks if latest_block > min_age_blocks else 0

    positions = []
    seen = set()

    # Pick older events first so each extracted position has enough forward horizon.
    ordered_events = sorted(events, key=lambda x: (x.get("block_number", 0), x.get("log_index", 0)))

    for e in ordered_events:
        user = (e.get("user") or "").lower()
        if not user or user == "0x":
            continue

        collateral_asset = e["collateral_asset"].lower()
        debt_asset = e["debt_asset"].lower()

        block_number = e.get("block_number")
        if block_number is None:
            receipt = rpc_call(rpc_url, "eth_getTransactionReceipt", [e["tx_hash"]])
            if receipt is None:
                continue
            block_number = parse_hex_int(receipt["blockNumber"])

        if block_number > max_seed_block:
            continue

        key = (user, collateral_asset, debt_asset)
        if key in seen:
            continue

        account = user_account_data_at_block(rpc_url, user, block_number)
        if account is None:
            continue

        hf = account["healthFactor"]
        total_coll_base = account["totalCollateralBase"]
        total_debt_base = account["totalDebtBase"]

        col_dec = token_decimals(rpc_url, collateral_asset, dec_cache)
        debt_dec = token_decimals(rpc_url, debt_asset, dec_cache)

        col_price_base = asset_price_base_at_block(rpc_url, collateral_asset, block_number, price_cache)
        debt_price_base = asset_price_base_at_block(rpc_url, debt_asset, block_number, price_cache)

        col_tokens = 0.0
        debt_tokens = 0.0

        if total_coll_base > 0 and col_price_base > 0:
            col_tokens = total_coll_base / col_price_base
        if total_debt_base > 0 and debt_price_base > 0:
            debt_tokens = total_debt_base / debt_price_base

        # Fallback to event-level amounts if account-based reconstruction is not available.
        if col_tokens <= 0:
            col_tokens = e["liquidated_collateral_amount"] / (10 ** col_dec)
        if debt_tokens <= 0:
            debt_tokens = e["debt_to_cover"] / (10 ** debt_dec)

        if col_tokens <= 0 or debt_tokens <= 0:
            continue

        # Avoid noisy dust positions from post-liquidation residuals.
        if col_tokens < 1e-8 or debt_tokens < 1e-8:
            continue

        ts = e.get("timestamp")
        if ts is None:
            ts = block_timestamp(rpc_url, block_number, ts_cache)

        positions.append(
            {
                "id": f"{user}:{collateral_asset}:{debt_asset}:{block_number}",
                "user": user,
                "collateral_asset": collateral_asset,
                "debt_asset": debt_asset,
                "collateral_tokens": col_tokens,
                "debt_tokens": debt_tokens,
                "seed_hf_1e18": hf,
                "seed_block": block_number,
                "seed_timestamp": int(ts),
                "source_tx_hash": e["tx_hash"],
                "account_snapshot": {
                    "total_collateral_base": total_coll_base,
                    "total_debt_base": total_debt_base,
                },
                "prices_seed": {
                    "collateral_price_base": col_price_base,
                    "debt_price_base": debt_price_base,
                    "base_currency_unit": base_unit,
                },
            }
        )

        seen.add(key)
        if len(positions) >= max_positions:
            break

    return positions


def main():
    parser = argparse.ArgumentParser(description="Extract real Aave user positions for multi-position simulation")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--max-positions", type=int, default=8)
    parser.add_argument("--min-position-age-days", type=int, default=7)
    parser.add_argument("--rpc-url", type=str, default="")
    parser.add_argument("--output", type=str, default="script/data/real_positions.json")
    args = parser.parse_args()

    rpc_url = args.rpc_url.strip() or os.getenv("MAINNET_RPC_URL", "").strip()
    if not rpc_url:
        print(json.dumps({"ok": False, "error": "RPC URL is required (--rpc-url or MAINNET_RPC_URL)"}))
        sys.exit(1)

    try:
        source, payload = select_event_payload(rpc_url, args.days, args.max_positions)
        events = payload["events"] if payload else []
        if not events:
            raise RuntimeError("No candidate events found")

        positions = build_positions(
            rpc_url,
            events,
            args.max_positions,
            args.min_position_age_days,
        )
        if not positions:
            raise RuntimeError("No usable positions extracted")

        result = {
            "source": source,
            "lookback_days": args.days,
            "positions_count": len(positions),
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "positions": positions,
        }

        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)

        print(json.dumps({
            "ok": True,
            "output": args.output,
            "source": source,
            "positions_count": len(positions),
        }))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()

