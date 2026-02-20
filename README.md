# AAVE Optimize - Smart Vault Risk Management Protocol

A non-custodial smart contract system built on **AAVE V3** that replaces costly liquidations with automated risk management. Instead of losing 5-8% to liquidation penalties, users pay a fraction (~0.5%) for proactive position protection.

## The Problem

When AAVE borrowers' Health Factor drops below 1.0, liquidators seize collateral with significant penalties:

| Cost Component | Typical Loss |
|----------------|:------------:|
| Liquidation Penalty | 5.0% |
| Slippage | 2.0% |
| MEV Extraction | 0.8% |
| Gas (liquidator) | Variable |
| **Total** | **~7.8%+** |

## The Solution

SmartVault wraps AAVE V3 positions in a per-user vault proxy. An off-chain bot monitors Health Factors and triggers **flash-loan-based deleverage** before liquidation occurs:

```
User Position (HF dropping)
    │
    ▼ HF < 1.05 (trigger threshold)
    │
SmartVault Bot detects risk
    │
    ▼ Flash Loan → Repay Debt → Withdraw Collateral → Swap → Repay Flash
    │
Position Safe (HF → 1.30 target)
    │
Cost: 0.5% fee + 0.3% slippage + reduced gas = ~0.8% total
```

## Architecture

```
┌─────────────────────────────────────────────────┐
│                  VaultFactory                     │
│  Creates per-user SmartVault clones (EIP-1167)   │
└──────────┬──────────────────────┬────────────────┘
           │                      │
    ┌──────▼──────┐       ┌──────▼──────┐
    │ SmartVault  │       │ SmartVault  │  ... (one per user)
    │  (Proxy)    │       │  (Proxy)    │
    └──────┬──────┘       └─────────────┘
           │
    ┌──────▼──────────────────────────────┐
    │           AAVE V3 Pool              │
    │  Supply / Borrow / Flash Loans      │
    └──────┬──────────────────────────────┘
           │
    ┌──────▼──────┐    ┌──────────────┐
    │ FeeManager  │    │ AAVE Oracle  │
    │ (Fees,      │    │ (Historical  │
    │  Discounts, │    │  Pricing)    │
    │  Referrals) │    └──────────────┘
    └─────────────┘
```

### Core Contracts

| Contract | Description |
|----------|-------------|
| `SmartVault.sol` | Per-user vault proxy wrapping AAVE V3 with 8 automated services |
| `VaultFactory.sol` | Factory creating minimal proxy clones, manages bot operations |
| `FeeManager.sol` | Fee accounting with volume discounts, referrals, and revenue distribution |
| `HealthFactorMath.sol` | Library for precise health factor calculations |

### Services (8 total)

| # | Service | Fee (BPS) | Description |
|---|---------|:---------:|-------------|
| 1 | **Protection** | 50 (0.5%) | Auto-deleverage when HF < trigger |
| 2 | **Leverage** | 10 (0.1%) | Flash-loan-based leverage up |
| 3 | **Deleverage** | 10 (0.1%) | Manual deleverage |
| 4 | **Collateral Swap** | 30 (0.3%) | Swap collateral assets atomically |
| 5 | **Debt Swap** | 30 (0.3%) | Swap debt assets atomically |
| 6 | **Stop-Loss / Take-Profit** | 50 (0.5%) | Price-triggered exits |
| 7 | **Auto-Compound** | 20 (0.2%) | Reinvest rewards into collateral |
| 8 | **Boost** | 20 (0.2%) | Flash-loan amplified yield |

## 1-Year Historical Backtest

We ran a comprehensive backtest analyzing **every real AAVE V3 liquidation event on Ethereum Mainnet** over the past 365 days (Feb 2025 - Feb 2026).

### Methodology

1. Fetched **16,697 real liquidation events** from Etherscan
2. For each event, queried **historical AAVE Oracle prices** at the exact block
3. Calculated actual liquidation cost (penalty + slippage + MEV + gas)
4. Compared with hypothetical SmartVault shield cost (fee + slippage + gas)
5. All prices use on-chain oracle data at the time of the event (not current prices)

### Results Summary

| Metric | Without SmartVault | With SmartVault | Savings |
|--------|:------------------:|:---------------:|:-------:|
| **Total Cost** | **$94,602,938** | **$11,206,214** | **$83,396,724** |
| Liquidation Penalty (5%) | $56,748,224 | $0 (avoided) | $56,748,224 |
| Slippage | $22,699,290 | $3,404,893 | $19,294,396 |
| MEV Extraction | $9,079,716 | $0 | $9,079,716 |
| Gas Cost | $6,075,709 | $2,126,498 | $3,949,211 |
| Vault Fee (0.5%) | — | $5,674,822 | — |

### Key Performance Indicators

| KPI | Value |
|-----|:-----:|
| Total Debt Liquidated | **$1,134,964,477** |
| Events Analyzed | **16,697** |
| Cost Reduction | **88.15%** |
| Net User Gain (Z) | **$63,110,795** |
| Average Savings per Event | **$4,995** |
| Vault Fee < Value Created | **Yes** |

### Monthly Breakdown

| Month | Liquidations | Debt Volume | Liq. Cost | Shield Cost | Savings |
|-------|:------------:|:-----------:|:---------:|:-----------:|:-------:|
| 2025-02 | 1,259 | $108.6M | $8.5M | $0.88M | **$7.6M** |
| 2025-03 | 2,547 | $68.5M | $5.5M | $0.59M | **$4.9M** |
| 2025-04 | 2,444 | $93.9M | $7.5M | $0.80M | **$6.7M** |
| 2025-05 | 153 | $4.9M | $0.4M | $0.04M | **$0.35M** |
| 2025-06 | 325 | $8.4M | $0.7M | $0.09M | **$0.63M** |
| 2025-07 | 181 | $3.6M | $0.4M | $0.07M | **$0.33M** |
| 2025-08 | 335 | $27.0M | $2.3M | $0.28M | **$2.0M** |
| 2025-09 | 298 | $19.7M | $1.6M | $0.18M | **$1.4M** |
| 2025-10 | 1,199 | $150.6M | $12.8M | $1.59M | **$11.2M** |
| 2025-11 | 1,971 | $235.2M | $19.1M | $2.13M | **$16.9M** |
| 2025-12 | 216 | $9.8M | $0.8M | $0.10M | **$0.73M** |
| 2026-01 | 1,635 | $134.9M | $11.3M | $1.34M | **$9.9M** |
| 2026-02 | 4,134 | $269.9M | $23.8M | $3.11M | **$20.7M** |

> **Key Observation:** Liquidation volume spikes during market downturns (Nov 2025: $235M, Feb 2026: $270M). SmartVault maintains a consistent ~88% cost reduction across all market conditions — both calm and volatile periods.

### Assumptions (Configurable)

| Parameter | Value | Description |
|-----------|:-----:|-------------|
| `penalty_bps` | 500 | AAVE 5% liquidation penalty |
| `liq_slippage_bps` | 200 | Liquidator slippage |
| `mev_bps` | 80 | MEV extraction |
| `shield_fee_bps` | 50 | SmartVault protection fee |
| `shield_slippage_bps` | 30 | Flash loan deleverage slippage |
| `shield_gas_multiplier` | 0.35 | Shield gas relative to liquidation gas |

## Project Structure

```
├── src/
│   ├── core/
│   │   ├── SmartVault.sol              # Main vault contract (8 services)
│   │   └── VaultFactory.sol            # Factory for per-user vault clones
│   ├── periphery/
│   │   └── FeeManager.sol              # Fee management, discounts, referrals
│   ├── libraries/
│   │   ├── HealthFactorMath.sol        # Health factor math library
│   │   ├── SafeTransfer.sol            # Safe ERC20 operations
│   │   └── Clones.sol                  # EIP-1167 minimal proxy
│   └── interfaces/                     # AAVE V3, Uniswap, ERC20 interfaces
│
├── test/
│   ├── unit/                           # Unit tests (BasicOps, FeeManager, EconomicValue)
│   ├── integration/                    # Full integration tests
│   ├── security/                       # Security audit tests
│   ├── fuzz/                           # Fuzz testing suite
│   └── historical/                     # Historical backtests (30d, 365d, parallel worlds)
│
├── script/
│   ├── Deploy.s.sol                    # Deployment script
│   └── data/                           # Python scripts for historical data analysis
│       ├── fetch_historical_liquidations.py   # Fetches real AAVE liquidations
│       └── simulate_30d_parallel_worlds.py    # Parallel worlds simulation
│
└── foundry.toml                        # Solidity 0.8.20, optimizer 200 runs, via_ir
```

## Getting Started

### Prerequisites

- [Foundry](https://book.getfoundry.sh/getting-started/installation)
- Python 3.8+
- Ethereum Mainnet RPC URL (e.g., Alchemy, Infura)

### Setup

```bash
git clone https://github.com/0xsurena/aave-optimize.git
cd aave-optimize
forge install
```

Create a `.env` file:

```env
MAINNET_RPC_URL=https://eth-mainnet.g.alchemy.com/v2/YOUR_KEY
ETHERSCAN_API_KEY=YOUR_KEY  # Optional, speeds up historical tests
```

### Build

```bash
forge build
```

### Test

```bash
# Unit tests (no RPC needed)
forge test --match-path "test/unit/*"

# Run 30-day historical backtest
forge test --match-test "test_historical_30d" --ffi -vv

# Run 1-year historical backtest (requires RPC + ~60 min)
forge test --match-test "test_historical_365d" --ffi -vv
```

### Run Historical Analysis Directly

```bash
# 30-day analysis
python script/data/fetch_historical_liquidations.py --days 30 --progress

# Full 1-year analysis
python script/data/fetch_historical_liquidations.py --days 365 --max-events 0 --progress
```

## Fee Structure & Revenue Distribution

```
Protocol Revenue
├── 50% → Treasury
├── 20% → Insurance Fund
├── 20% → Operations
└── 10% → Referral Vault
```

Volume discount tiers:

| Tier | Volume Threshold | Discount |
|------|:----------------:|:--------:|
| Base | $0 | 0% |
| Silver | $100K | 10% |
| Gold | $500K | 20% |
| Platinum | $2M | 30% |

## Security

- Non-custodial: users maintain full control of their AAVE positions
- Per-user vault isolation via EIP-1167 minimal proxies
- Health factor safety checks on every operation (`MIN_HF_AFTER_ACTION = 1.05`)
- Atomic flash loan operations — no partial state changes
- Bot operations restricted to authorized addresses only

## License

MIT
