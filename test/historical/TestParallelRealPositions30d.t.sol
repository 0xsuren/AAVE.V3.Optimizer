// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "forge-std/StdJson.sol";

contract TestParallelRealPositions30d is Test {
    using stdJson for string;

    string internal constant POSITIONS_FILE = "script/data/real_positions.json";
    string internal constant RESULT_FILE = "script/data/parallel_real_positions_30d.json";

    function test_parallel_real_positions_30d() public {
        string memory rpcUrl = vm.rpcUrl("mainnet");

        string[] memory fetchCmd = new string[](10);
        fetchCmd[0] = "python";
        fetchCmd[1] = "script/data/fetch_real_positions.py";
        fetchCmd[2] = "--days";
        fetchCmd[3] = "30";
        fetchCmd[4] = "--max-positions";
        fetchCmd[5] = "6";
        fetchCmd[6] = "--rpc-url";
        fetchCmd[7] = rpcUrl;
        fetchCmd[8] = "--output";
        fetchCmd[9] = POSITIONS_FILE;
        vm.ffi(fetchCmd);

        string memory positionsJson = vm.readFile(POSITIONS_FILE);
        uint256 positionsCount = positionsJson.readUint(".positions_count");
        assertGt(positionsCount, 0, "No real positions extracted");

        string[] memory simCmd = new string[](12);
        simCmd[0] = "python";
        simCmd[1] = "script/data/simulate_parallel_real_positions.py";
        simCmd[2] = "--positions-file";
        simCmd[3] = POSITIONS_FILE;
        simCmd[4] = "--days";
        simCmd[5] = "30";
        simCmd[6] = "--max-positions";
        simCmd[7] = "6";
        simCmd[8] = "--rpc-url";
        simCmd[9] = rpcUrl;
        simCmd[10] = "--output";
        simCmd[11] = RESULT_FILE;
        vm.ffi(simCmd);

        string memory resultJson = vm.readFile(RESULT_FILE);

        uint256 startBlock = resultJson.readUint(".start_block_min");
        vm.createSelectFork(rpcUrl, startBlock);

        uint256 simulatedPositions = resultJson.readUint(".positions_simulated");
        uint256 baselineTotalCost = resultJson.readUint(".summary.baseline_total_cost_usd_6");
        uint256 vaultTotalCost = resultJson.readUint(".summary.vault_total_cost_usd_6");
        int256 netGain = resultJson.readInt(".summary.net_gain_formula_usd_6");

        uint256 baselineLiquidations = resultJson.readUint(".summary.baseline_liquidations");
        uint256 vaultLiquidations = resultJson.readUint(".summary.vault_liquidations");

        uint256 penaltyAvoided = resultJson.readUint(".summary.penalty_avoided_usd_6");
        int256 gasSaved = resultJson.readInt(".summary.gas_saved_usd_6");
        int256 slippageSaved = resultJson.readInt(".summary.slippage_saved_usd_6");
        uint256 vaultFees = resultJson.readUint(".summary.vault_fees_usd_6");

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("30-day simulation over multiple real Aave user positions (Baseline vs SmartVault).");
        emit log_named_uint("positions_extracted", positionsCount);
        emit log_named_uint("positions_simulated", simulatedPositions);
        emit log_named_uint("baseline_total_cost_usd_6", baselineTotalCost);
        emit log_named_uint("vault_total_cost_usd_6", vaultTotalCost);
        emit log_named_int("net_gain_formula_usd_6", netGain);
        emit log_named_uint("penalty_avoided_usd_6", penaltyAvoided);
        emit log_named_int("gas_saved_usd_6", gasSaved);
        emit log_named_int("slippage_saved_usd_6", slippageSaved);
        emit log_named_uint("vault_fees_usd_6", vaultFees);
        emit log_named_uint("baseline_liquidations", baselineLiquidations);
        emit log_named_uint("vault_liquidations", vaultLiquidations);

        assertGt(simulatedPositions, 0, "No positions simulated");
        assertLt(vaultTotalCost, baselineTotalCost, "vault_total_cost >= baseline_total_cost");
        assertGt(netGain, 0, "net_gain <= 0");
        assertLe(vaultLiquidations, baselineLiquidations, "vault_liquidations > baseline_liquidations");

        emit log_string("[PASS REASON]");
        emit log_string("Across real user positions, SmartVault shows lower cost and positive net gain over 30 days.");
    }
}
