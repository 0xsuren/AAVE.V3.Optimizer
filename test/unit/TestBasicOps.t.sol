// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../helpers/BaseTest.sol";

contract TestBasicOps is BaseTest {
    function test_deposit_WETH()
        public
        withPassLog("Deposit WETH collateral into SmartVault", "User WETH balance decreased and Aave collateral became > 0")
    {
        uint256 balBefore = IERC20(WETH).balanceOf(user);
        _depositETH(10 ether);
        assertEq(IERC20(WETH).balanceOf(user), balBefore - 10 ether);
        (uint256 col,,,,,) = _getPosition();
        assertGt(col, 0, "Collateral should be > 0");
    }

    function test_borrow_USDC()
        public
        withPassLog("Borrow USDC against deposited collateral", "User received borrowed USDC and debt was recorded")
    {
        _depositETH(10 ether);
        uint256 usdcBefore = IERC20(USDC).balanceOf(user);
        _borrowUSDC(5_000e6);
        assertEq(IERC20(USDC).balanceOf(user), usdcBefore + 5_000e6);
        (, uint256 debt,,,,) = _getPosition();
        assertGt(debt, 0, "Debt should be > 0");
    }

    function test_borrow_unsafe_reverts()
        public
        withPassLog("Unsafe borrow attempt should revert", "Borrow above safety threshold reverted as expected")
    {
        _depositETH(5 ether);
        vm.prank(user);
        vm.expectRevert();
        userVault.borrow(USDC, 200_000e6);
    }

    function test_repay_partial()
        public
        withPassLog("Partial debt repayment flow", "Debt after repay became smaller than before")
    {
        _depositETH(10 ether);
        _borrowUSDC(8_000e6);
        (, uint256 debtBefore,,,,) = _getPosition();

        vm.startPrank(user);
        IERC20(USDC).approve(address(userVault), 4_000e6);
        userVault.repay(USDC, 4_000e6);
        vm.stopPrank();

        (, uint256 debtAfter,,,,) = _getPosition();
        assertLt(debtAfter, debtBefore, "Debt should decrease");
    }

    function test_withdraw_noBorrow()
        public
        withPassLog("Withdraw collateral when no debt exists", "User received exact withdrawn WETH amount")
    {
        _depositETH(10 ether);
        vm.prank(user);
        userVault.withdraw(WETH, 5 ether);
        assertEq(IERC20(WETH).balanceOf(user), 95 ether);
    }

    function test_withdraw_withBorrow_safe()
        public
        withPassLog("Withdraw collateral while debt exists but remain safe", "Health factor stayed above 1.05 after withdraw")
    {
        _depositETH(10 ether);
        _borrowUSDC(4_000e6);
        vm.prank(user);
        userVault.withdraw(WETH, 1 ether);
        uint256 hf = _getHF();
        assertGt(hf, 1.05e18, "Should remain safe");
    }

    function test_withdraw_withBorrow_unsafe_reverts()
        public
        withPassLog("Unsafe withdraw with outstanding debt should revert", "Withdraw reverted due to unsafe HF")
    {
        _depositETH(10 ether);
        _borrowUSDC(12_000e6);
        vm.prank(user);
        vm.expectRevert();
        userVault.withdraw(WETH, 8 ether);
    }
}
