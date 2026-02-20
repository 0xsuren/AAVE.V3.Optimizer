// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../helpers/BaseTest.sol";

contract TestFuzz is BaseTest {
    function testFuzz_deposit_anyAmount(uint256 amount)
        public
        withPassLog("Fuzz deposit across amount range", "Every bounded amount produced positive collateral")
    {
        amount = bound(amount, 0.01 ether, 10 ether);
        vm.startPrank(user);
        IERC20(WETH).approve(address(userVault), amount);
        userVault.deposit(WETH, amount);
        vm.stopPrank();

        (uint256 col,,,,,) = _getPosition();
        assertGt(col, 0);
    }

    function testFuzz_borrow_alwaysSafe(uint256 borrowAmount)
        public
        withPassLog("Fuzz borrow safety envelope", "Successful borrows always kept HF >= 1.05")
    {
        _depositETH(10 ether);
        borrowAmount = bound(borrowAmount, 100e6, 20_000e6);
        vm.prank(user);
        try userVault.borrow(USDC, borrowAmount) {
            uint256 hf = _getHF();
            assertGe(hf, 1.05e18);
        } catch {}
    }

    function testFuzz_feeCalculation_bounded(uint256 volume)
        public
        withPassLog("Fuzz fee calculation bounds", "Calculated leverage fee stayed within min/max bps")
    {
        volume = bound(volume, 1e8, 100_000_000e8);
        (uint256 feeBPS,) = feeManager.calculateFee(
            address(userVault),
            FeeManager.Service.LEVERAGE,
            volume
        );
        assertGe(feeBPS, 5);
        assertLe(feeBPS, 30);
    }
}
