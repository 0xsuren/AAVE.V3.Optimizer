// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../helpers/BaseTest.sol";

contract TestFeeManager is BaseTest {
    function test_feeConfig_defaults()
        public
        withPassLog("Read default fee config for protection", "Base/min/max fee values match expected defaults")
    {
        (uint256 baseBPS, uint256 minBPS, uint256 maxBPS, bool active) =
            feeManager.feeConfigs(FeeManager.Service.PROTECTION);
        assertEq(baseBPS, 50);
        assertEq(minBPS, 10);
        assertEq(maxBPS, 100);
        assertTrue(active);
    }

    function test_volumeDiscount_noDiscount()
        public
        withPassLog("Fee calculation below discount tiers", "Leverage fee remained at base 10 bps")
    {
        (uint256 feeBPS,) = feeManager.calculateFee(
            address(userVault),
            FeeManager.Service.LEVERAGE,
            1_000e8
        );
        assertEq(feeBPS, 10);
    }

    function test_volumeDiscount_tier1()
        public
        withPassLog("Tier-1 volume discount application", "Fee reduced from 10 bps to 9 bps")
    {
        _simulateVolume(address(userVault), 100_001e8);
        (uint256 feeBPS,) = feeManager.calculateFee(
            address(userVault),
            FeeManager.Service.LEVERAGE,
            1_000e8
        );
        assertEq(feeBPS, 9);
    }

    function test_volumeDiscount_tier4_whale()
        public
        withPassLog("Whale discount tier application", "Fee hit minimum 5 bps at high cumulative volume")
    {
        _simulateVolume(address(userVault), 5_000_001e8);
        (uint256 feeBPS,) = feeManager.calculateFee(
            address(userVault),
            FeeManager.Service.LEVERAGE,
            1_000e8
        );
        assertEq(feeBPS, 5);
    }

    function test_referral_registration()
        public
        withPassLog("Referral registration for a newly created vault", "Referrer and referral count updated")
    {
        address newUser = makeAddr("newUser");
        vm.prank(newUser);
        address newVault = factory.createVault();

        feeManager.registerReferral(newVault, user);

        assertEq(feeManager.referrerOf(newVault), user);
        assertEq(feeManager.referralCount(user), 1);
    }

    function test_feeDistribution()
        public
        withPassLog("Distribute collected protocol fees", "Treasury balance increased after distribution")
    {
        deal(USDC, address(feeManager), 10_000e6);
        uint256 treasuryBefore = IERC20(USDC).balanceOf(treasury);
        feeManager.distribute(USDC);
        uint256 treasuryAfter = IERC20(USDC).balanceOf(treasury);
        assertGt(treasuryAfter, treasuryBefore);
    }

    function test_adminCanUpdateFees()
        public
        withPassLog("Admin updates fee configuration", "Updated base fee persisted in storage")
    {
        vm.prank(deployer);
        feeManager.updateFeeConfig(
            FeeManager.Service.PROTECTION,
            30,
            10,
            80,
            true
        );

        (uint256 baseBPS,,,) = feeManager.feeConfigs(FeeManager.Service.PROTECTION);
        assertEq(baseBPS, 30);
    }

    function test_nonAdmin_cannotUpdateFees()
        public
        withPassLog("Non-admin fee update attempt", "Call reverted with !ADMIN as expected")
    {
        vm.prank(attacker);
        vm.expectRevert("!ADMIN");
        feeManager.updateFeeConfig(
            FeeManager.Service.PROTECTION,
            0,
            0,
            0,
            false
        );
    }

    function test_feeCannotExceedCap()
        public
        withPassLog("Fee cap enforcement", "Update above cap reverted with FEE_TOO_HIGH")
    {
        vm.prank(deployer);
        vm.expectRevert("FEE_TOO_HIGH");
        feeManager.updateFeeConfig(
            FeeManager.Service.PROTECTION,
            300,
            100,
            300,
            true
        );
    }

    function _simulateVolume(address vault, uint256 volume) internal {
        vm.store(
            address(feeManager),
            keccak256(abi.encode(vault, uint256(7))),
            bytes32(volume)
        );
    }
}
