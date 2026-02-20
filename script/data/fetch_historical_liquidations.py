#!/usr/bin/env python3
import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from typing import Optional

AAVE_V3_POOL = "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"
AAVE_V3_ORACLE = "0x54586bE62E3c3580375aE3723C145253060Ca0C2"
WETH = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"

LIQUIDATION_TOPIC = "0xe413a321e8681d831f4dbccbca790d2952b56f977908e45be37335533e005286"
DECIMALS_SELECTOR = "0x313ce567"
GET_ASSET_PRICE_SELECTOR = "0xb3596f07"
BASE_CURRENCY_UNIT_SELECTOR = "0x8c89b64f"

STABLE_ASSETS = {
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",  # USDC
    "0xdac17f958d2ee523a2206206994597c13d831ec7",  # USDT
    "0x6b175474e89094c44da98b954eedeac495271d0f",  # DAI
    "0x853d955acef822db058eb8505911ed77f175b99e",  # FRAX
    "0x5f98805a4e8be255a32880fdec7f6728c6568ba0",  # LUSD
    "0x4c9edd5852cd905f086c759e8383e09bff1e68b3",  # USDe
}


# -----------------------------
# HTTP / RPC helpers
# -----------------------------

def http_get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "shield-historical-test/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def http_post_json(url: str, payload: dict):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "shield-historical-test/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def rpc_call(rpc_url: str, method: str, params):
    last_err = None
    for attempt in range(5):
        try:
            resp = http_post_json(
                rpc_url,
                {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            )
            if "error" in resp:
                raise RuntimeError(f"RPC error {method}: {resp['error']}")
            return resp["result"]
        except Exception as e:
            last_err = e
            msg = str(e)
            # Do not retry deterministic range-limit errors; caller may downshift chunk size.
            if "eth_getLogs range is too large" in msg or "up to a 10 block range" in msg or ("400" in msg and "getLogs" in method):
                raise
            if attempt < 4:
                time.sleep(0.4 * (attempt + 1))
            else:
                raise
    raise last_err


def parse_hex_int(v: str) -> int:
    return int(v, 16)


def to_usd6(v: float) -> int:
    return int(round(v * 1_000_000))


def topic_to_address(topic: str) -> str:
    return "0x" + topic[-40:]


# -----------------------------
# Decoding helpers
# -----------------------------

def decode_liquidation_log(log: dict):
    topics = log.get("topics", [])
    data = log.get("data", "0x")
    if len(topics) < 4:
        return None
    raw = data[2:]
    if len(raw) < 64 * 4:
        return None

    debt_to_cover = int(raw[0:64], 16)
    liq_col_amount = int(raw[64:128], 16)

    tx_hash = log.get("transactionHash") or log.get("transaction_hash")
    block_number = log.get("blockNumber") or log.get("block_number")
    log_index = log.get("logIndex") or log.get("log_index")

    if tx_hash is None or block_number is None or log_index is None:
        return None

    return {
        "tx_hash": tx_hash,
        "block_number": parse_hex_int(block_number) if isinstance(block_number, str) else int(block_number),
        "log_index": parse_hex_int(log_index) if isinstance(log_index, str) else int(log_index),
        "collateral_asset": topic_to_address(topics[1]).lower(),
        "debt_asset": topic_to_address(topics[2]).lower(),
        "user": topic_to_address(topics[3]).lower(),
        "debt_to_cover": debt_to_cover,
        "liquidated_collateral_amount": liq_col_amount,
    }


# -----------------------------
# Data sources
# -----------------------------

def fetch_from_subgraph(days: int):
    subgraph_url = os.getenv("AAVE_SUBGRAPH_URL", "").strip()
    if not subgraph_url:
        return None

    start_ts = int(time.time()) - days * 86400
    query = """
    query Liquidations($first: Int!, $skip: Int!, $startTime: Int!) {
      liquidationCalls(
        first: $first
        skip: $skip
        where: { timestamp_gte: $startTime }
        orderBy: timestamp
        orderDirection: desc
      ) {
        id
        timestamp
        principalAmount
        collateralAmount
        principalReserve { underlyingAsset }
        collateralReserve { underlyingAsset }
      }
    }
    """

    events = []
    skip = 0
    while True:
        resp = http_post_json(
            subgraph_url,
            {
                "query": query,
                "variables": {"first": 1000, "skip": skip, "startTime": start_ts},
            },
        )

        if "errors" in resp:
            raise RuntimeError(f"Subgraph returned errors: {resp['errors']}")

        rows = resp.get("data", {}).get("liquidationCalls", [])
        if not rows:
            break

        for row in rows:
            tx_hash = row["id"].split(":")[0].lower()
            if not tx_hash.startswith("0x"):
                tx_hash = "0x" + tx_hash
            events.append(
                {
                    "tx_hash": tx_hash,
                    "block_number": None,
                    "log_index": 0,
                    "collateral_asset": row["collateralReserve"]["underlyingAsset"].lower(),
                    "debt_asset": row["principalReserve"]["underlyingAsset"].lower(),
                    "user": "",
                    "debt_to_cover": int(row["principalAmount"]),
                    "liquidated_collateral_amount": int(row["collateralAmount"]),
                    "timestamp": int(row["timestamp"]),
                }
            )

        skip += len(rows)

    events.sort(key=lambda x: x.get("timestamp", 0), reverse=True)
    return {"events": events, "from_block": None, "to_block": None}


def _etherscan_fetch_chunk(api_key: str, chunk_from: int, chunk_to: int, max_events: int):
    """Fetch liquidation logs from Etherscan for a single block range chunk."""
    offset = 1000 if max_events <= 0 else min(1000, max_events)
    page = 1
    events = []

    while True:
        # Etherscan limit: page * offset <= 10000
        if page * offset > 10000:
            break

        params = {
            "chainid": "1",
            "module": "logs",
            "action": "getLogs",
            "fromBlock": str(chunk_from),
            "toBlock": str(chunk_to),
            "address": AAVE_V3_POOL,
            "topic0": LIQUIDATION_TOPIC,
            "page": str(page),
            "offset": str(offset),
            "sort": "desc",
            "apikey": api_key,
        }
        url = "https://api.etherscan.io/v2/api?" + urllib.parse.urlencode(params)

        # Rate limit: Etherscan free tier allows 5 calls/sec
        time.sleep(0.25)

        resp = http_get_json(url)

        status = str(resp.get("status", "0"))
        if status != "1":
            result = resp.get("result", "")
            msg = resp.get("message", "NOTOK")
            if isinstance(result, str) and "No records found" in result:
                break
            if "Result window is too large" in str(result) or "Result window is too large" in str(msg):
                break
            raise RuntimeError(f"Etherscan logs error: {msg} | {result}")

        rows = resp.get("result", [])
        if not rows:
            break

        for row in rows:
            decoded = decode_liquidation_log(row)
            if not decoded:
                continue

            ts_hex = row.get("timeStamp")
            if ts_hex:
                decoded["timestamp"] = parse_hex_int(ts_hex)

            gas_used = row.get("gasUsed")
            gas_price = row.get("gasPrice")
            if gas_used and gas_price:
                decoded["gas_used"] = parse_hex_int(gas_used)
                decoded["gas_price"] = parse_hex_int(gas_price)

            events.append(decoded)
            if max_events > 0 and len(events) >= max_events:
                break

        if max_events > 0 and len(events) >= max_events:
            break
        if len(rows) < offset:
            break

        page += 1

    return events


def fetch_from_etherscan(rpc_url: str, days: int, max_events: int, progress: bool = False):
    api_key = os.getenv("ETHERSCAN_API_KEY", "").strip() or os.getenv("ETHERSCAN_KEY", "").strip()
    if not api_key:
        return None

    latest_block = parse_hex_int(rpc_call(rpc_url, "eth_blockNumber", []))
    approx_blocks = max(1, int(days * 24 * 60 * 60 / 12))
    from_block = max(0, latest_block - approx_blocks)

    # Split into ~30-day chunks to avoid Etherscan's page*offset<=10000 limit
    blocks_per_chunk = int(30 * 24 * 60 * 60 / 12)  # ~30 days
    events = []
    chunk_end = latest_block

    chunk_idx = 0
    total_chunks = max(1, (approx_blocks + blocks_per_chunk - 1) // blocks_per_chunk)

    while chunk_end >= from_block:
        chunk_start = max(from_block, chunk_end - blocks_per_chunk + 1)

        if progress:
            chunk_idx += 1
            print(f"[etherscan] chunk {chunk_idx}/{total_chunks} | blocks {chunk_start}-{chunk_end} | {len(events)} events so far", file=sys.stderr, flush=True)

        remaining = (max_events - len(events)) if max_events > 0 else 0
        chunk_events = _etherscan_fetch_chunk(api_key, chunk_start, chunk_end, remaining)
        events.extend(chunk_events)

        if max_events > 0 and len(events) >= max_events:
            break

        chunk_end = chunk_start - 1

    if progress:
        print(f"[etherscan] done | {len(events)} total events fetched", file=sys.stderr, flush=True)

    events.sort(key=lambda x: (x["block_number"], x["log_index"]), reverse=True)
    if max_events > 0:
        events = events[:max_events]
    return {"events": events, "from_block": from_block, "to_block": latest_block}


def fetch_from_rpc(rpc_url: str, days: int, max_events: int, progress: bool = False):
    latest_block = parse_hex_int(rpc_call(rpc_url, "eth_blockNumber", []))
    approx_blocks = max(1, int(days * 24 * 60 * 60 / 12))
    from_block = max(0, latest_block - approx_blocks)

    events = []
    chunk = 2000
    current_to = latest_block
    total_blocks = latest_block - from_block
    last_pct = -1

    while current_to >= from_block:
        current_from = max(from_block, current_to - chunk + 1)

        if progress:
            scanned = latest_block - current_to
            pct = int(scanned * 100 / total_blocks) if total_blocks > 0 else 100
            if pct != last_pct:
                print(f"[fetch] {pct}% scanned | {len(events)} events found", file=sys.stderr, flush=True)
                last_pct = pct

        try:
            logs = rpc_call(
                rpc_url,
                "eth_getLogs",
                [
                    {
                        "fromBlock": hex(current_from),
                        "toBlock": hex(current_to),
                        "address": AAVE_V3_POOL,
                        "topics": [LIQUIDATION_TOPIC],
                    }
                ],
            )
        except Exception as e:
            msg = str(e)
            if "eth_getLogs requests with up to a 10 block range" in msg:
                chunk = 10
            elif "eth_getLogs range is too large" in msg or "400" in msg or "Bad Request" in msg:
                chunk = min(chunk, 1000)
            else:
                raise

            current_from = max(from_block, current_to - chunk + 1)
            logs = rpc_call(
                rpc_url,
                "eth_getLogs",
                [
                    {
                        "fromBlock": hex(current_from),
                        "toBlock": hex(current_to),
                        "address": AAVE_V3_POOL,
                        "topics": [LIQUIDATION_TOPIC],
                    }
                ],
            )

        for log in logs:
            decoded = decode_liquidation_log(log)
            if decoded:
                events.append(decoded)

        if max_events > 0 and len(events) >= max_events:
            break

        current_to = current_from - 1

    if progress:
        print(f"[fetch] 100% done | {len(events)} total events", file=sys.stderr, flush=True)

    events.sort(key=lambda x: (x["block_number"], x["log_index"]), reverse=True)
    if max_events > 0:
        events = events[:max_events]
    return {"events": events, "from_block": from_block, "to_block": latest_block}


# -----------------------------
# Pricing / gas helpers
# -----------------------------

def fetch_eth_price_usd_current() -> float:
    try:
        data = http_get_json("https://api.coingecko.com/api/v3/simple/price?ids=ethereum&vs_currencies=usd")
        return float(data["ethereum"]["usd"])
    except Exception:
        return 3000.0


def fetch_token_prices_current_usd(assets):
    prices = {a.lower(): 1.0 for a in assets if a.lower() in STABLE_ASSETS}
    need = [a.lower() for a in assets if a.lower() not in STABLE_ASSETS]
    if not need:
        return prices

    quoted = urllib.parse.quote(",".join(sorted(set(need))), safe=",")
    url = (
        "https://api.coingecko.com/api/v3/simple/token_price/ethereum?contract_addresses="
        f"{quoted}&vs_currencies=usd"
    )
    try:
        data = http_get_json(url)
        for a in need:
            price = data.get(a, {}).get("usd")
            prices[a] = float(price) if price is not None else 0.0
    except Exception:
        for a in need:
            prices[a] = 0.0
    return prices


def token_decimals(rpc_url: str, token: str, cache: dict):
    token = token.lower()
    if token in cache:
        return cache[token]

    try:
        result = rpc_call(
            rpc_url,
            "eth_call",
            [{"to": token, "data": DECIMALS_SELECTOR}, "latest"],
        )
        decimals = int(result, 16) if result and result != "0x" else 18
    except Exception:
        decimals = 18

    cache[token] = decimals
    return decimals


def _encode_get_asset_price_calldata(asset: str) -> str:
    clean = asset.lower().replace("0x", "")
    return GET_ASSET_PRICE_SELECTOR + ("0" * 24) + clean


def base_currency_unit(rpc_url: str) -> int:
    try:
        result = rpc_call(
            rpc_url,
            "eth_call",
            [{"to": AAVE_V3_ORACLE, "data": BASE_CURRENCY_UNIT_SELECTOR}, "latest"],
        )
        unit = int(result, 16)
        return unit if unit > 0 else 100_000_000
    except Exception:
        return 100_000_000


def oracle_asset_price_base_at_block(
    rpc_url: str,
    asset: str,
    block_number: int,
    cache: dict,
) -> int:
    key = (asset.lower(), block_number)
    if key in cache:
        return cache[key]

    calldata = _encode_get_asset_price_calldata(asset)
    try:
        result = rpc_call(
            rpc_url,
            "eth_call",
            [{"to": AAVE_V3_ORACLE, "data": calldata}, hex(block_number)],
        )
        price = int(result, 16) if result and result != "0x" else 0
    except Exception:
        price = 0

    cache[key] = price
    return price


def tx_gas_usd(rpc_url: str, tx_hash: str, eth_price_usd: float, event: Optional[dict] = None):
    # Etherscan logs API includes gasUsed and gasPrice.
    if event is not None and event.get("gas_used") is not None and event.get("gas_price") is not None:
        gas_used = int(event["gas_used"])
        gas_price = int(event["gas_price"])
        gas_eth = (gas_used * gas_price) / 1e18
        gas_usd = gas_eth * eth_price_usd
        return gas_usd, gas_used, event.get("block_number"), gas_eth

    tx = rpc_call(rpc_url, "eth_getTransactionByHash", [tx_hash])
    receipt = rpc_call(rpc_url, "eth_getTransactionReceipt", [tx_hash])
    if tx is None or receipt is None:
        return 0.0, None, None, 0.0

    gas_used = parse_hex_int(receipt["gasUsed"])
    gas_price_hex = tx.get("gasPrice")
    if gas_price_hex is None:
        gas_price_hex = receipt.get("effectiveGasPrice", "0x0")
    gas_price = parse_hex_int(gas_price_hex)
    gas_eth = (gas_used * gas_price) / 1e18
    gas_usd = gas_eth * eth_price_usd
    block_number = parse_hex_int(receipt["blockNumber"])
    return gas_usd, gas_used, block_number, gas_eth


def block_timestamp(rpc_url: str, block_number: int, cache: dict):
    if block_number in cache:
        return cache[block_number]
    blk = rpc_call(rpc_url, "eth_getBlockByNumber", [hex(block_number), False])
    ts = parse_hex_int(blk["timestamp"])
    cache[block_number] = ts
    return ts


# -----------------------------
# Core analysis
# -----------------------------

def run_analysis(args):
    rpc_url = os.getenv("MAINNET_RPC_URL", "").strip()
    if not rpc_url:
        raise RuntimeError("MAINNET_RPC_URL is required")

    source = None
    payload = None
    subgraph_err = None
    etherscan_err = None

    try:
        payload = fetch_from_subgraph(args.days)
        if payload is None:
            raise RuntimeError("AAVE_SUBGRAPH_URL not set")
        source = "subgraph"
    except Exception as e:
        subgraph_err = e

    if payload is None:
        try:
            payload = fetch_from_etherscan(rpc_url, args.days, args.max_events, progress=args.progress)
            if payload is not None:
                source = "etherscan_logs"
        except Exception as e:
            etherscan_err = e

    if payload is None:
        source = "rpc_logs"
        payload = fetch_from_rpc(rpc_url, args.days, args.max_events, progress=args.progress)
        if subgraph_err:
            print(f"[info] subgraph unavailable, fallback: {subgraph_err}")
        if etherscan_err:
            print(f"[info] etherscan unavailable, fallback: {etherscan_err}")

    events = payload["events"]
    if not events:
        raise RuntimeError("No liquidation events found in lookback window")

    if args.max_events > 0:
        events = events[: args.max_events]

    base_unit = base_currency_unit(rpc_url)

    use_current_prices = args.price_mode == "current"
    if use_current_prices:
        assets = sorted({e["debt_asset"].lower() for e in events})
        current_prices_usd = fetch_token_prices_current_usd(assets)
        current_eth_usd = fetch_eth_price_usd_current()
    else:
        current_prices_usd = {}
        current_eth_usd = 0.0

    decimals_cache = {}
    block_ts_cache = {}
    oracle_price_cache = {}

    total_debt_usd = 0.0
    total_penalty_usd = 0.0
    total_liq_slippage_usd = 0.0
    total_mev_usd = 0.0
    total_gas_liq_usd = 0.0

    total_vault_fee_usd = 0.0
    total_shield_slippage_usd = 0.0
    total_gas_shield_usd = 0.0

    analyzed = 0
    sample = []
    monthly_data = {}

    total_events = len(events)
    for idx, e in enumerate(events):
        debt_asset = e["debt_asset"].lower()

        # Need block number for timestamp-based pricing and historical state reads.
        block_hint = e.get("block_number")
        if block_hint is None:
            _, _, block_hint, _ = tx_gas_usd(rpc_url, e["tx_hash"], 0.0, e)
            if block_hint is None:
                continue

        decimals = token_decimals(rpc_url, debt_asset, decimals_cache)

        if use_current_prices:
            debt_price_usd = current_prices_usd.get(debt_asset, 0.0)
            if debt_price_usd <= 0:
                continue
            debt_tokens = e["debt_to_cover"] / (10 ** decimals)
            debt_usd = debt_tokens * debt_price_usd

            gas_usd, _, block_number, _ = tx_gas_usd(rpc_url, e["tx_hash"], current_eth_usd, e)
            if block_number is None:
                continue
        else:
            debt_price_base = oracle_asset_price_base_at_block(
                rpc_url,
                debt_asset,
                block_hint,
                oracle_price_cache,
            )
            if debt_price_base == 0 and debt_asset in STABLE_ASSETS:
                debt_price_base = base_unit
            if debt_price_base == 0:
                continue

            debt_base = (e["debt_to_cover"] * debt_price_base) / (10 ** decimals)
            debt_usd = debt_base / base_unit

            weth_price_base = oracle_asset_price_base_at_block(
                rpc_url,
                WETH,
                block_hint,
                oracle_price_cache,
            )
            if weth_price_base == 0:
                weth_price_usd = fetch_eth_price_usd_current()
            else:
                weth_price_usd = weth_price_base / base_unit

            gas_usd, _, block_number, gas_eth = tx_gas_usd(rpc_url, e["tx_hash"], weth_price_usd, e)
            if block_number is None:
                continue
            # Make sure gas uses exact historical WETH price if we had to resolve block via receipt.
            if block_number != block_hint:
                weth_price_base = oracle_asset_price_base_at_block(
                    rpc_url,
                    WETH,
                    block_number,
                    oracle_price_cache,
                )
                if weth_price_base > 0:
                    gas_usd = gas_eth * (weth_price_base / base_unit)

        ts = e.get("timestamp")
        if ts is None:
            ts = block_timestamp(rpc_url, block_number, block_ts_cache)

        penalty_usd = debt_usd * args.penalty_bps / 10000
        liq_slippage_usd = debt_usd * args.liq_slippage_bps / 10000
        mev_usd = debt_usd * args.mev_bps / 10000

        vault_fee_usd = debt_usd * args.shield_fee_bps / 10000
        shield_slippage_usd = debt_usd * args.shield_slippage_bps / 10000
        shield_gas_usd = gas_usd * args.shield_gas_multiplier

        liq_total = penalty_usd + liq_slippage_usd + mev_usd + gas_usd
        shield_total = vault_fee_usd + shield_slippage_usd + shield_gas_usd
        savings = liq_total - shield_total

        total_debt_usd += debt_usd
        total_penalty_usd += penalty_usd
        total_liq_slippage_usd += liq_slippage_usd
        total_mev_usd += mev_usd
        total_gas_liq_usd += gas_usd

        total_vault_fee_usd += vault_fee_usd
        total_shield_slippage_usd += shield_slippage_usd
        total_gas_shield_usd += shield_gas_usd
        analyzed += 1

        # Monthly breakdown
        month_key = dt.datetime.utcfromtimestamp(ts).strftime("%Y-%m")
        if month_key not in monthly_data:
            monthly_data[month_key] = {"events": 0, "debt_usd": 0.0, "liq_cost_usd": 0.0, "shield_cost_usd": 0.0, "savings_usd": 0.0}
        monthly_data[month_key]["events"] += 1
        monthly_data[month_key]["debt_usd"] += debt_usd
        monthly_data[month_key]["liq_cost_usd"] += liq_total
        monthly_data[month_key]["shield_cost_usd"] += shield_total
        monthly_data[month_key]["savings_usd"] += savings

        if args.progress and analyzed % 50 == 0:
            print(f"[analyze] {analyzed}/{total_events} events processed", file=sys.stderr, flush=True)

        if len(sample) < 25:
            sample.append(
                {
                    "tx_hash": e["tx_hash"],
                    "timestamp": int(ts),
                    "debt_asset": debt_asset,
                    "debt_usd_6": to_usd6(debt_usd),
                    "liq_total_usd_6": to_usd6(liq_total),
                    "shield_total_usd_6": to_usd6(shield_total),
                    "savings_usd_6": to_usd6(savings),
                }
            )

    if analyzed == 0:
        raise RuntimeError("Could not analyze any event (missing prices or tx data)")

    total_liq_total = total_penalty_usd + total_liq_slippage_usd + total_mev_usd + total_gas_liq_usd
    total_shield_total = total_vault_fee_usd + total_shield_slippage_usd + total_gas_shield_usd

    x_penalty_avoided = total_penalty_usd
    y_gas_saved = total_gas_liq_usd - total_gas_shield_usd

    # User-provided KPI definitions.
    protection_cost = total_vault_fee_usd + total_shield_slippage_usd + total_gas_shield_usd
    value_saved = total_penalty_usd - protection_cost
    slippage_saved = total_liq_slippage_usd - total_shield_slippage_usd
    z_net_gain = value_saved + y_gas_saved + slippage_saved - total_vault_fee_usd

    value_created = total_liq_total - total_shield_total
    fee_lt_value_created = total_vault_fee_usd < value_created

    result = {
        "source": source,
        "lookback_days": args.days,
        "from_block": payload["from_block"],
        "to_block": payload["to_block"],
        "fetched_events": len(events),
        "analyzed_events": analyzed,
        "assumptions": {
            "price_mode": args.price_mode,
            "base_currency_unit": base_unit,
            "penalty_bps": args.penalty_bps,
            "liq_slippage_bps": args.liq_slippage_bps,
            "mev_bps": args.mev_bps,
            "shield_fee_bps": args.shield_fee_bps,
            "shield_slippage_bps": args.shield_slippage_bps,
            "shield_gas_multiplier_milli": int(args.shield_gas_multiplier * 1000),
        },
        "total_debt_usd_6": to_usd6(total_debt_usd),
        "total_penalty_usd_6": to_usd6(total_penalty_usd),
        "total_liq_slippage_usd_6": to_usd6(total_liq_slippage_usd),
        "total_mev_usd_6": to_usd6(total_mev_usd),
        "total_gas_liq_usd_6": to_usd6(total_gas_liq_usd),
        "total_vault_fees_usd_6": to_usd6(total_vault_fee_usd),
        "total_shield_slippage_usd_6": to_usd6(total_shield_slippage_usd),
        "total_gas_shield_usd_6": to_usd6(total_gas_shield_usd),
        "total_liquidation_cost_usd_6": to_usd6(total_liq_total),
        "total_shield_cost_usd_6": to_usd6(total_shield_total),
        "value_created_usd_6": to_usd6(value_created),
        "x_penalty_avoided_usd_6": to_usd6(x_penalty_avoided),
        "y_gas_saved_usd_6": to_usd6(y_gas_saved),
        "slippage_saved_usd_6": to_usd6(slippage_saved),
        "z_net_gain_usd_6": to_usd6(z_net_gain),
        "fee_lt_value_created": fee_lt_value_created,
        "avg_savings_per_event_usd_6": to_usd6(value_created / analyzed),
        "savings_percentage": round((value_created / total_liq_total) * 100, 2) if total_liq_total > 0 else 0.0,
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "monthly_breakdown": sorted(
            [
                {
                    "month": k,
                    "events": v["events"],
                    "debt_usd_6": to_usd6(v["debt_usd"]),
                    "liq_cost_usd_6": to_usd6(v["liq_cost_usd"]),
                    "shield_cost_usd_6": to_usd6(v["shield_cost_usd"]),
                    "savings_usd_6": to_usd6(v["savings_usd"]),
                }
                for k, v in monthly_data.items()
            ],
            key=lambda x: x["month"],
        ),
        "sample_events": sample,
    }

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    print(
        json.dumps(
            {
                "ok": True,
                "output": args.output,
                "source": source,
                "price_mode": args.price_mode,
                "analyzed_events": analyzed,
                "x_penalty_avoided_usd_6": result["x_penalty_avoided_usd_6"],
                "y_gas_saved_usd_6": result["y_gas_saved_usd_6"],
                "z_net_gain_usd_6": result["z_net_gain_usd_6"],
                "fee_lt_value_created": fee_lt_value_created,
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description="Fetch Aave liquidations and compare liquidation vs shield costs")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--max-events", type=int, default=250)
    parser.add_argument("--output", type=str, default="script/data/aave_30d_analysis.json")

    parser.add_argument("--price-mode", type=str, default="aave_oracle", choices=["aave_oracle", "current"])

    parser.add_argument("--penalty-bps", type=int, default=500)
    parser.add_argument("--liq-slippage-bps", type=int, default=200)
    parser.add_argument("--mev-bps", type=int, default=80)
    parser.add_argument("--shield-fee-bps", type=int, default=50)
    parser.add_argument("--shield-slippage-bps", type=int, default=30)
    parser.add_argument("--shield-gas-multiplier", type=float, default=0.35)
    parser.add_argument("--progress", action="store_true", default=False)

    args = parser.parse_args()

    try:
        run_analysis(args)
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()

