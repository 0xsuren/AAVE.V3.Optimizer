// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "forge-std/StdJson.sol";

/// @title 1-Year Historical Liquidation Backtest
/// @notice Fetches all real AAVE V3 liquidation events from the past 365 days
///         and compares liquidation cost vs SmartVault shield cost.
contract TestHistorical365d is Test {
    using stdJson for string;

    string internal constant OUT_FILE = "script/data/aave_365d_analysis.json";

    function test_historical_365d_economic_proof() public {
        string memory rpcUrl = vm.envString("MAINNET_RPC_URL");

        // Fetch all liquidation events from the past 365 days (no event limit).
        string[] memory cmd = new string[](14);
        cmd[0] = "python";
        cmd[1] = "script/data/fetch_historical_liquidations.py";
        cmd[2] = "--days";
        cmd[3] = "365";
        cmd[4] = "--max-events";
        cmd[5] = "0";
        cmd[6] = "--output";
        cmd[7] = OUT_FILE;
        cmd[8] = "--shield-gas-multiplier";
        cmd[9] = "0.35";
        cmd[10] = "--price-mode";
        cmd[11] = "aave_oracle";
        cmd[12] = "--progress";
        cmd[13] = "";

        vm.ffi(cmd);

        string memory json = vm.readFile(OUT_FILE);
        string memory source = json.readString(".source");
        string memory priceMode = json.readString(".assumptions.price_mode");

        if (_eq(source, "rpc_logs") || _eq(source, "etherscan_logs")) {
            uint256 startBlock = json.readUint(".from_block");
            vm.createSelectFork(rpcUrl, startBlock);
        } else {
            vm.createSelectFork(rpcUrl);
        }

        // ─── Core metrics ───
        uint256 analyzedEvents = json.readUint(".analyzed_events");
        uint256 totalDebt = json.readUint(".total_debt_usd_6");
        uint256 xPenaltyAvoided = json.readUint(".x_penalty_avoided_usd_6");
        uint256 yGasSaved = json.readUint(".y_gas_saved_usd_6");
        int256 zNetGain = json.readInt(".z_net_gain_usd_6");

        uint256 vaultFees = json.readUint(".total_vault_fees_usd_6");
        uint256 valueCreated = json.readUint(".value_created_usd_6");
        bool feeLtValue = json.readBool(".fee_lt_value_created");

        uint256 liqTotal = json.readUint(".total_liquidation_cost_usd_6");
        uint256 shieldTotal = json.readUint(".total_shield_cost_usd_6");
        uint256 slippageSaved = json.readUint(".slippage_saved_usd_6");

        // ─── Summary table ───
        emit log_string("================================================================");
        emit log_string("  1-YEAR AAVE V3 LIQUIDATION BACKTEST (365 days)");
        emit log_string("================================================================");
        emit log_named_string("data_source", source);
        emit log_named_string("price_mode", priceMode);
        emit log_named_uint("analyzed_events", analyzedEvents);
        emit log_string("----------------------------------------------------------------");
        emit log_string("  WITHOUT SmartVault (Liquidation)");
        emit log_string("----------------------------------------------------------------");
        emit log_named_uint("total_debt_liquidated_usd", totalDebt / 1e6);
        emit log_named_uint("total_liquidation_cost_usd", liqTotal / 1e6);
        emit log_named_uint("  penalty_5pct_usd", xPenaltyAvoided / 1e6);
        emit log_string("----------------------------------------------------------------");
        emit log_string("  WITH SmartVault (Shield)");
        emit log_string("----------------------------------------------------------------");
        emit log_named_uint("total_shield_cost_usd", shieldTotal / 1e6);
        emit log_named_uint("  vault_fees_usd", vaultFees / 1e6);
        emit log_string("----------------------------------------------------------------");
        emit log_string("  NET SAVINGS");
        emit log_string("----------------------------------------------------------------");
        emit log_named_uint("value_created_usd", valueCreated / 1e6);
        emit log_named_uint("penalty_avoided_usd", xPenaltyAvoided / 1e6);
        emit log_named_uint("gas_saved_usd", yGasSaved / 1e6);
        emit log_named_uint("slippage_saved_usd", slippageSaved / 1e6);
        emit log_named_int("net_gain_usd", zNetGain / 1e6);
        emit log_string("================================================================");

        // ─── Assertions ───
        assertTrue(_eq(priceMode, "aave_oracle"), "Price mode must be historical aave_oracle");
        assertGt(analyzedEvents, 0, "No historical liquidation events analyzed");
        assertGt(xPenaltyAvoided, 0, "X (penalty avoided) should be > 0");
        assertGt(yGasSaved, 0, "Y (gas saved) should be > 0");
        assertGt(zNetGain, 0, "Z (net gain) should be > 0");
        assertLt(shieldTotal, liqTotal, "Shield total cost must be lower than direct liquidation cost");
        assertTrue(feeLtValue, "Vault fee must be lower than value created");
        assertLt(vaultFees, valueCreated, "vault fees >= value created");

        emit log_string("[PASS] 365-day historical data confirms SmartVault economic benefit.");
    }

    function _eq(string memory a, string memory b) internal pure returns (bool) {
        return keccak256(bytes(a)) == keccak256(bytes(b));
    }
}
