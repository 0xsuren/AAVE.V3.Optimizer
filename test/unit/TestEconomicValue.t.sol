// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../../src/core/SmartVault.sol";
import "../../src/periphery/FeeManager.sol";

contract TestEconomicValue is Test {
    uint256 internal constant BPS = 10000;
    uint256 internal constant USD6 = 1e6;
    uint256 internal constant USD8 = 1e8;

    SmartVault internal vault;
    FeeManager internal feeManager;

    function setUp() public {
        vault = new SmartVault();
        feeManager = new FeeManager(address(0x1001), address(0x1002), address(0x1003));
    }

    function test_economic_protectionCheaperThanLiquidation_caseStudy() public {
        uint256 positionUsd = 60_000 * USD6;

        // Aave liquidation style loss model: penalty + forced slippage + mev + gas.
        uint256 aaveCost = _liquidationCost(positionUsd, 500, 200, 80, 150 * USD6);

        // Shield style protection: protocol fee + controlled slippage + bot gas.
        uint256 shieldCost = _shieldProtectionCost(
            positionUsd,
            vault.PROTECTION_FEE_BPS(),
            30,
            30 * USD6
        );

        uint256 savings = aaveCost - shieldCost;

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Compare liquidation loss vs shield protection cost on a realistic position.");
        emit log_named_uint("aave_cost_usd_6dec", aaveCost);
        emit log_named_uint("shield_cost_usd_6dec", shieldCost);
        emit log_named_uint("user_savings_usd_6dec", savings);

        assertLt(shieldCost, aaveCost, "Shield must be cheaper than liquidation");
        assertGt(savings, 4_000 * USD6, "Savings should be economically meaningful");

        emit log_string("[PASS REASON]");
        emit log_string("Protection path is materially cheaper than liquidation path.");
    }

    function testFuzz_economic_protectionCheaperAcrossPositionSizes(uint96 rawPositionUsd) public {
        uint256 positionUsd = bound(uint256(rawPositionUsd), 10_000 * USD6, 5_000_000 * USD6);

        uint256 aaveCost = _liquidationCost(positionUsd, 500, 150, 50, 120 * USD6);
        uint256 shieldCost = _shieldProtectionCost(
            positionUsd,
            vault.PROTECTION_FEE_BPS(),
            40,
            25 * USD6
        );

        assertLt(shieldCost, aaveCost, "Protection should stay cheaper over bounded range");
    }

    function test_economic_userKeepsAtLeast90PercentOfPenaltyAvoidance() public {
        uint256 liquidationPenaltyBps = 500;
        uint256 shieldFeeBps = vault.PROTECTION_FEE_BPS();

        uint256 retainedValueBps = ((liquidationPenaltyBps - shieldFeeBps) * BPS) /
            liquidationPenaltyBps;

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Validate fee delta: liquidation penalty vs protection fee.");
        emit log_named_uint("liquidation_penalty_bps", liquidationPenaltyBps);
        emit log_named_uint("shield_fee_bps", shieldFeeBps);
        emit log_named_uint("retained_value_bps", retainedValueBps);

        assertEq(shieldFeeBps, 50, "Configured protection fee should be 0.5%");
        assertGe(retainedValueBps, 9000, "User should retain at least 90% of avoided penalty");

        emit log_string("[PASS REASON]");
        emit log_string("User retains >= 90% of penalty that would otherwise be paid.");
    }

    function test_economic_debtSwapFastPayback() public {
        uint256 debtUsd = 50_000 * USD6;

        // 15% -> 3.5% variable borrow migration example.
        uint256 annualCostOld = _bps(debtUsd, 1500);
        uint256 annualCostNew = _bps(debtUsd, 350);
        uint256 annualSavings = annualCostOld - annualCostNew;

        // One-off debt swap fee assumption: 0.2%.
        uint256 migrationFee = _bps(debtUsd, 20);

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Check if debt-rate migration fee is paid back quickly.");
        emit log_named_uint("annual_savings_usd_6dec", annualSavings);
        emit log_named_uint("migration_fee_usd_6dec", migrationFee);

        assertGt(annualSavings, migrationFee * 12, "Breakeven should be below one month");

        emit log_string("[PASS REASON]");
        emit log_string("Annual rate savings exceed migration fee by a wide margin.");
    }

    function test_economic_discountTierLowersUserFee() public {
        address userVault = address(0xBEEF);

        (uint256 baseFeeBps,) = feeManager.calculateFee(
            userVault,
            FeeManager.Service.LEVERAGE,
            1_000 * USD8
        );

        (uint256 discountedFeeBps,) = feeManager.calculateFee(
            userVault,
            FeeManager.Service.LEVERAGE,
            5_000_001 * USD8
        );

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Verify fee schedule benefits high-volume users.");
        emit log_named_uint("base_fee_bps", baseFeeBps);
        emit log_named_uint("discounted_fee_bps", discountedFeeBps);

        assertEq(baseFeeBps, 10, "Base leverage fee should be 10 bps");
        assertEq(discountedFeeBps, 5, "Discounted leverage fee should be 5 bps");
        assertLt(discountedFeeBps, baseFeeBps, "Discount tier should lower fee");

        emit log_string("[PASS REASON]");
        emit log_string("Whale tier fee is lower than base fee.");
    }

    function _liquidationCost(
        uint256 notionalUsd,
        uint256 penaltyBps,
        uint256 slippageBps,
        uint256 mevBps,
        uint256 gasUsd
    ) internal pure returns (uint256) {
        return
            _bps(notionalUsd, penaltyBps) +
            _bps(notionalUsd, slippageBps) +
            _bps(notionalUsd, mevBps) +
            gasUsd;
    }

    function _shieldProtectionCost(
        uint256 notionalUsd,
        uint256 feeBps,
        uint256 slippageBps,
        uint256 gasUsd
    ) internal pure returns (uint256) {
        return _bps(notionalUsd, feeBps) + _bps(notionalUsd, slippageBps) + gasUsd;
    }

    function _bps(uint256 amount, uint256 bps) internal pure returns (uint256) {
        return (amount * bps) / BPS;
    }
}
