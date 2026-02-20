// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../../src/core/SmartVault.sol";
import "../../src/core/VaultFactory.sol";
import "../../src/periphery/FeeManager.sol";
import "../../src/interfaces/IAaveV3Pool.sol";
import "../../src/interfaces/IERC20.sol";

contract BaseTest is Test {
    address constant WETH = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;
    address constant USDC = 0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48;
    address constant USDT = 0xdAC17F958D2ee523a2206206994597C13D831ec7;
    address constant DAI = 0x6B175474E89094C44Da98b954EedeAC495271d0F;
    address constant WBTC = 0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599;
    address constant WSTETH = 0x7f39C581F595B53c5cb19bD0b3f8dA6c935E2Ca0;
    address constant LINK = 0x514910771AF9Ca656af840dff83E8264EcF986CA;

    address public deployer = makeAddr("deployer");
    address public user = makeAddr("user");
    address public bot = makeAddr("bot");
    address public attacker = makeAddr("attacker");
    address public treasury = makeAddr("treasury");

    SmartVault public vaultImpl;
    VaultFactory public factory;
    FeeManager public feeManager;
    SmartVault public userVault;

    modifier withPassLog(string memory about, string memory passReason) {
        _logStart(about);
        _;
        _logPass(passReason);
    }

    function setUp() public virtual {
        vm.createSelectFork(vm.envString("MAINNET_RPC_URL"));

        vm.startPrank(deployer);
        feeManager = new FeeManager(treasury, treasury, deployer);
        vaultImpl = new SmartVault();
        factory = new VaultFactory(address(vaultImpl), bot, address(feeManager));
        vm.stopPrank();

        vm.prank(user);
        address vaultAddr = factory.createVault();
        userVault = SmartVault(payable(vaultAddr));

        _fundUser(user);
    }

    function _fundUser(address _user) internal {
        deal(WETH, _user, 100 ether);
        deal(USDC, _user, 500_000e6);
        deal(DAI, _user, 500_000e18);
        deal(WBTC, _user, 5e8);
        deal(LINK, _user, 10_000e18);
        deal(WSTETH, _user, 50 ether);
    }

    function _depositETH(uint256 amount) internal {
        vm.startPrank(user);
        IERC20(WETH).approve(address(userVault), amount);
        userVault.deposit(WETH, amount);
        vm.stopPrank();
    }

    function _borrowUSDC(uint256 amount) internal {
        vm.prank(user);
        userVault.borrow(USDC, amount);
    }

    function _getHF() internal view returns (uint256) {
        return userVault.getHealthFactor();
    }

    function _getPosition() internal view returns (
        uint256 col,
        uint256 debt,
        uint256 avail,
        uint256 liqT,
        uint256 ltv,
        uint256 hf
    ) {
        return userVault.getPosition();
    }

    function _logStart(string memory about) internal {
        console2.log("========================================");
        console2.log("[TEST ABOUT]");
        console2.log(about);
    }

    function _logPass(string memory passReason) internal {
        console2.log("[PASS REASON]");
        console2.log(passReason);
    }
}
