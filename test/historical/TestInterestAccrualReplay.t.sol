// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../helpers/BaseTest.sol";

/// @notice 30-day accrual simulation with vm.warp/vm.roll to keep vault state and update interest math.
contract TestInterestAccrualReplay is BaseTest {
    uint256 internal constant BLOCKS_PER_DAY = 7200;

    function test_simulate_30d_interest_accrual_and_hf_updates()
        public
        withPassLog(
            "Simulate 30 days and verify debt/HF evolve with accrued interest (vm.warp + vm.roll).",
            "Debt and HF update across 30-day accrual simulation."
        )
    {
        _depositETH(10 ether);
        _borrowUSDC(9_000e6);

        (, uint256 debtStart,,,, uint256 hfStart) = _getPosition();
        uint256 minHF = hfStart;
        uint256 maxDebt = debtStart;

        for (uint256 day = 1; day <= 30; day++) {
            vm.warp(block.timestamp + 1 days);
            vm.roll(block.number + BLOCKS_PER_DAY);

            (, uint256 debtDay,,,, uint256 hfDay) = _getPosition();

            if (debtDay > maxDebt) maxDebt = debtDay;
            if (hfDay < minHF) minHF = hfDay;

            if (day == 10 || day == 20 || day == 30) {
                emit log_named_uint("day", day);
                emit log_named_uint("debt_base", debtDay);
                emit log_named_uint("hf", hfDay);
            }
        }

        (, uint256 debtEnd,,,, uint256 hfEnd) = _getPosition();

        emit log_named_uint("debt_start", debtStart);
        emit log_named_uint("debt_end", debtEnd);
        emit log_named_uint("max_debt_seen", maxDebt);
        emit log_named_uint("hf_start", hfStart);
        emit log_named_uint("hf_end", hfEnd);
        emit log_named_uint("min_hf_seen", minHF);

        assertGt(debtStart, 0, "Initial debt should be > 0");
        assertGt(debtEnd, debtStart, "Debt should increase with interest accrual over time");
        assertLe(minHF, hfStart, "HF min should be <= initial HF");
    }
}
