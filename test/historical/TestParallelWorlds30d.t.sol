// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "forge-std/StdJson.sol";

contract TestParallelWorlds30d is Test {
    using stdJson for string;

    string internal constant OUT_FILE = "script/data/parallel_worlds_30d.json";

    function test_parallel_worlds_30d_economic_superiority() public {
        string memory rpcUrl = vm.envString("MAINNET_RPC_URL");

        string[] memory cmd = new string[](8);
        cmd[0] = "python";
        cmd[1] = "script/data/simulate_30d_parallel_worlds.py";
        cmd[2] = "--days";
        cmd[3] = "30";
        cmd[4] = "--output";
        cmd[5] = OUT_FILE;
        cmd[6] = "--target-leverage";
        cmd[7] = "2.2";

        vm.ffi(cmd);

        string memory json = vm.readFile(OUT_FILE);

        uint256 dayCount = json.readUint(".days");
        uint256 startBlock = json.readUint(".start_block");
        vm.createSelectFork(rpcUrl, startBlock);

        uint256 baselineTotalCost = json.readUint(".summary.baseline_total_cost_usd_6");
        uint256 vaultTotalCost = json.readUint(".summary.vault_total_cost_usd_6");
        int256 netGain = json.readInt(".summary.net_gain_formula_usd_6");
        int256 equityGain = json.readInt(".summary.equity_gain_vs_baseline_usd_6");

        uint256 penaltyAvoided = json.readUint(".summary.penalty_avoided_usd_6");
        int256 gasSaved = json.readInt(".summary.gas_saved_usd_6");
        int256 slippageSaved = json.readInt(".summary.slippage_saved_usd_6");
        uint256 vaultFees = json.readUint(".summary.vault_fees_usd_6");

        uint256 baselineLiquidations = json.readUint(".summary.baseline_liquidations");
        uint256 vaultLiquidations = json.readUint(".summary.vault_liquidations");

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("30-day parallel-world simulation (Baseline vs SmartVault) with daily HF/risk/gas/slippage/fee accounting.");
        emit log_named_uint("days", dayCount);
        emit log_named_uint("baseline_total_cost_usd_6", baselineTotalCost);
        emit log_named_uint("vault_total_cost_usd_6", vaultTotalCost);
        emit log_named_int("net_gain_formula_usd_6", netGain);
        emit log_named_int("equity_gain_vs_baseline_usd_6", equityGain);
        emit log_named_uint("penalty_avoided_usd_6", penaltyAvoided);
        emit log_named_int("gas_saved_usd_6", gasSaved);
        emit log_named_int("slippage_saved_usd_6", slippageSaved);
        emit log_named_uint("vault_fees_usd_6", vaultFees);
        emit log_named_uint("baseline_liquidations", baselineLiquidations);
        emit log_named_uint("vault_liquidations", vaultLiquidations);

        assertEq(dayCount, 30, "Simulation must run 30 days");
        assertLt(vaultTotalCost, baselineTotalCost, "Vault total cost should be lower than baseline");
        assertGt(netGain, 0, "Net gain should be positive");
        assertGe(equityGain, 0, "Vault ending equity should be >= baseline");
        assertLe(vaultLiquidations, baselineLiquidations, "Vault should not increase liquidation count");

        emit log_string("[PASS REASON]");
        emit log_string("Over 30 days, SmartVault produced lower total cost and positive user net gain versus baseline.");
    }
}

