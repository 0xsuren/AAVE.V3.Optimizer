// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "forge-std/StdJson.sol";

contract TestHistoricalEconomicProof is Test {
    using stdJson for string;

    string internal constant OUT_FILE = "script/data/aave_30d_analysis.json";

    function test_historical_30d_economic_proof_X_Y_Z() public {
        string memory rpcUrl = vm.envString("MAINNET_RPC_URL");

        // Keep runtime bounded for CI/local feedback while still using real history.
        string[] memory cmd = new string[](12);
        cmd[0] = "python";
        cmd[1] = "script/data/fetch_historical_liquidations.py";
        cmd[2] = "--days";
        cmd[3] = "30";
        cmd[4] = "--max-events";
        cmd[5] = "80";
        cmd[6] = "--output";
        cmd[7] = OUT_FILE;
        cmd[8] = "--shield-gas-multiplier";
        cmd[9] = "0.35";
        cmd[10] = "--price-mode";
        cmd[11] = "aave_oracle";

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

        uint256 analyzedEvents = json.readUint(".analyzed_events");
        uint256 xPenaltyAvoided = json.readUint(".x_penalty_avoided_usd_6");
        uint256 yGasSaved = json.readUint(".y_gas_saved_usd_6");
        int256 zNetGain = json.readInt(".z_net_gain_usd_6");

        uint256 vaultFees = json.readUint(".total_vault_fees_usd_6");
        uint256 valueCreated = json.readUint(".value_created_usd_6");
        bool feeLtValue = json.readBool(".fee_lt_value_created");

        uint256 liqTotal = json.readUint(".total_liquidation_cost_usd_6");
        uint256 shieldTotal = json.readUint(".total_shield_cost_usd_6");

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("30-day historical Aave liquidation dataset with historical oracle pricing: compare direct liquidation vs SmartVault protection economics.");
        emit log_named_string("data_source", source);
        emit log_named_string("price_mode", priceMode);
        emit log_named_uint("analyzed_events", analyzedEvents);
        emit log_named_uint("X_penalty_avoided_usd_6", xPenaltyAvoided);
        emit log_named_uint("Y_gas_saved_usd_6", yGasSaved);
        emit log_named_int("Z_net_gain_usd_6", zNetGain);
        emit log_named_uint("vault_fees_usd_6", vaultFees);
        emit log_named_uint("value_created_usd_6", valueCreated);
        emit log_named_uint("liquidation_total_usd_6", liqTotal);
        emit log_named_uint("shield_total_usd_6", shieldTotal);

        assertTrue(_eq(priceMode, "aave_oracle"), "Price mode must be historical aave_oracle");
        assertGt(analyzedEvents, 0, "No historical liquidation events analyzed");
        assertGt(xPenaltyAvoided, 0, "X should be > 0");
        assertGt(yGasSaved, 0, "Y should be > 0");
        assertGt(zNetGain, 0, "Z should be > 0");

        assertLt(shieldTotal, liqTotal, "Shield total cost must be lower than direct liquidation cost");
        assertTrue(feeLtValue, "Vault fee must be lower than value created");
        assertLt(vaultFees, valueCreated, "vault fees >= value created");

        emit log_string("[PASS REASON]");
        emit log_string("Historical 30-day data supports economic adoption: X,Y,Z positive and fee < created value.");
    }

    function _eq(string memory a, string memory b) internal pure returns (bool) {
        return keccak256(bytes(a)) == keccak256(bytes(b));
    }
}

