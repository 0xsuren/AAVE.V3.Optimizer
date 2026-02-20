// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../helpers/BaseTest.sol";

contract TestSecurity is BaseTest {
    address constant AAVE_POOL = 0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2;

    function test_onlyOwner_deposit()
        public
        withPassLog("Access control on deposit", "Non-owner deposit reverted with !OWNER")
    {
        vm.prank(attacker);
        vm.expectRevert(bytes("!OWNER"));
        userVault.deposit(WETH, 1 ether);
    }

    function test_onlyOwner_borrow()
        public
        withPassLog("Access control on borrow", "Non-owner borrow reverted with !OWNER")
    {
        vm.prank(attacker);
        vm.expectRevert(bytes("!OWNER"));
        userVault.borrow(USDC, 1_000e6);
    }

    function test_onlyOwner_withdraw()
        public
        withPassLog("Access control on withdraw", "Non-owner withdraw reverted with !OWNER")
    {
        _depositETH(1 ether);
        vm.prank(attacker);
        vm.expectRevert(bytes("!OWNER"));
        userVault.withdraw(WETH, 1 ether);
    }

    function test_onlyOwner_leverage()
        public
        withPassLog("Access control on leverage", "Non-owner leverage reverted with !OWNER")
    {
        vm.prank(attacker);
        vm.expectRevert(bytes("!OWNER"));
        userVault.executeLeverage(WETH, USDC, 1 ether, 20000, 0, 3000);
    }

    function test_onlyBot_protection()
        public
        withPassLog("Bot-only guard on protection", "Owner call reverted with !BOT")
    {
        vm.prank(user);
        vm.expectRevert(bytes("!BOT"));
        userVault.executeProtection(WETH, USDC, 1 ether, 0, 3000);
    }

    function test_onlyBot_stopLoss()
        public
        withPassLog("Bot-only guard on stop-loss execution", "Attacker call reverted with !BOT")
    {
        vm.prank(attacker);
        vm.expectRevert(bytes("!BOT"));
        userVault.executeStopLoss(WETH, USDC, 0, 3000);
    }

    function test_flashLoan_externalCall_reverts()
        public
        withPassLog("Flashloan callback origin check", "Direct external callback reverted with !POOL")
    {
        vm.prank(attacker);
        vm.expectRevert(bytes("!POOL"));
        userVault.executeOperation(
            WETH,
            100 ether,
            1 ether,
            attacker,
            abi.encode(uint8(0), WETH, USDC, uint256(0), uint24(3000), uint256(20000))
        );
    }

    function test_flashLoan_wrongInitiator_reverts()
        public
        withPassLog("Flashloan initiator check", "Callback reverted with !SELF when initiator mismatched")
    {
        vm.prank(AAVE_POOL);
        vm.expectRevert(bytes("!SELF"));
        userVault.executeOperation(
            WETH,
            100 ether,
            1 ether,
            attacker,
            abi.encode(uint8(0), WETH, USDC, uint256(0), uint24(3000), uint256(20000))
        );
    }

    function test_doubleInit_reverts()
        public
        withPassLog("Initialization lock", "Second initialize call reverted with ALREADY_INIT")
    {
        vm.expectRevert(bytes("ALREADY_INIT"));
        userVault.initialize(attacker, attacker, attacker);
    }

    function test_factory_duplicateVault_reverts()
        public
        withPassLog("Single-vault-per-user rule", "Second createVault call reverted with EXISTS")
    {
        vm.prank(user);
        vm.expectRevert(bytes("EXISTS"));
        factory.createVault();
    }

    function test_emergencyWithdraw_onlyOwner()
        public
        withPassLog("Emergency withdraw permissions", "Only owner could execute emergency withdraw and received funds")
    {
        _depositETH(1 ether);

        vm.prank(attacker);
        vm.expectRevert(bytes("!OWNER"));
        userVault.emergencyWithdraw(WETH);

        vm.prank(bot);
        vm.expectRevert(bytes("!OWNER"));
        userVault.emergencyWithdraw(WETH);

        uint256 balBefore = IERC20(WETH).balanceOf(user);
        vm.prank(user);
        userVault.emergencyWithdraw(WETH);
        uint256 balAfter = IERC20(WETH).balanceOf(user);
        assertGt(balAfter, balBefore);
    }

    function test_rescueTokens()
        public
        withPassLog("Rescue accidental token transfers", "Owner rescued LINK tokens from vault")
    {
        deal(LINK, address(userVault), 1_000e18);
        vm.prank(user);
        userVault.rescueTokens(LINK);
        assertGt(IERC20(LINK).balanceOf(user), 0);
    }
}
