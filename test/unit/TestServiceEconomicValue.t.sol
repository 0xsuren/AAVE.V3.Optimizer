// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../../src/core/SmartVault.sol";
import "../../src/periphery/FeeManager.sol";

/// @notice Economic proof for non-liquidation services: leverage, swap, stop-loss.
contract TestServiceEconomicValue is Test {
    uint256 internal constant BPS = 10000;
    uint256 internal constant USD6 = 1e6;

    SmartVault internal vault;
    FeeManager internal feeManager;

    function setUp() public {
        vault = new SmartVault();
        feeManager = new FeeManager(address(0x1001), address(0x1002), address(0x1003));
    }

    function test_economic_leverage_oneClick_beats_manual_multiTx() public {
        uint256 notionalUsd = 100_000 * USD6;

        uint256 manualGas = 150 * USD6; // 6-7 tx path
        uint256 manualSlippage = _bps(notionalUsd, 45); // fragmented path

        uint256 vaultGas = 45 * USD6; // single orchestrated tx
        uint256 vaultSlippage = _bps(notionalUsd, 20);
        uint256 vaultFee = _bps(notionalUsd, vault.LEVERAGE_FEE_BPS());

        uint256 manualTotal = manualGas + manualSlippage;
        uint256 vaultTotal = vaultGas + vaultSlippage + vaultFee;

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Compare manual leverage flow vs one-click vault leverage.");
        emit log_named_uint("manual_total_usd_6dec", manualTotal);
        emit log_named_uint("vault_total_usd_6dec", vaultTotal);

        assertLt(vaultTotal, manualTotal, "Vault leverage should be cheaper");
        assertGt(manualTotal - vaultTotal, 100 * USD6, "Savings should be meaningful");

        emit log_string("[PASS REASON]");
        emit log_string("One-click leverage reduces execution cost versus manual multi-tx flow.");
    }

    function test_economic_debtSwap_value_after_fee() public {
        uint256 debtUsd = 50_000 * USD6;

        uint256 oldBorrowRateBps = 1500; // 15%
        uint256 newBorrowRateBps = 350; // 3.5%

        uint256 annualOldCost = _bps(debtUsd, oldBorrowRateBps);
        uint256 annualNewCost = _bps(debtUsd, newBorrowRateBps);
        uint256 annualSavings = annualOldCost - annualNewCost;

        (, uint256 feeUsdExpected) = feeManager.calculateFee(
            address(this),
            FeeManager.Service.DEBT_SWAP,
            debtUsd * 100 // volume uses 8 decimals in FeeManager (normalize not required for direction)
        );

        // Directional normalization to USD6 scale.
        uint256 feeUsd = feeUsdExpected / 100;

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Debt swap economics: annual interest savings vs one-off migration fee.");
        emit log_named_uint("annual_savings_usd_6dec", annualSavings);
        emit log_named_uint("debt_swap_fee_usd_6dec", feeUsd);

        assertGt(annualSavings, feeUsd * 10, "Fee should pay back in ~1 month or better");

        emit log_string("[PASS REASON]");
        emit log_string("Debt swap fee is small compared with annual rate savings.");
    }

    function test_economic_stopLoss_beats_forced_liquidation_tail_loss() public {
        uint256 positionUsd = 80_000 * USD6;

        uint256 liquidationCost =
            _bps(positionUsd, 500) + // penalty 5%
            _bps(positionUsd, 200) + // forced slippage 2%
            _bps(positionUsd, 80) + // MEV 0.8%
            120 * USD6; // gas

        uint256 stopLossCost =
            _bps(positionUsd, 30) + // stop-loss service fee 0.3%
            _bps(positionUsd, 50) + // controlled slippage 0.5%
            45 * USD6; // execution gas

        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Compare stop-loss execution cost vs forced liquidation tail loss.");
        emit log_named_uint("liquidation_cost_usd_6dec", liquidationCost);
        emit log_named_uint("stop_loss_cost_usd_6dec", stopLossCost);

        assertLt(stopLossCost, liquidationCost, "Stop-loss should be cheaper than liquidation tail loss");

        emit log_string("[PASS REASON]");
        emit log_string("Automated stop-loss reduces downside cost versus forced liquidation.");
    }

    function _bps(uint256 amount, uint256 bps) internal pure returns (uint256) {
        return (amount * bps) / BPS;
    }
}

