// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Script.sol";
import "../src/core/SmartVault.sol";
import "../src/core/VaultFactory.sol";
import "../src/periphery/FeeManager.sol";

contract Deploy is Script {
    function run() external {
        uint256 key = vm.envUint("DEPLOYER_KEY");
        address botAddr = vm.envAddress("BOT_ADDRESS");
        address treasury = vm.envAddress("TREASURY");
        address insurance = vm.envAddress("INSURANCE");
        address ops = vm.envAddress("OPS_WALLET");

        vm.startBroadcast(key);

        FeeManager fee = new FeeManager(treasury, insurance, ops);
        SmartVault impl = new SmartVault();
        VaultFactory factory = new VaultFactory(address(impl), botAddr, address(fee));

        vm.stopBroadcast();

        console.log("FeeManager:", address(fee));
        console.log("Implementation:", address(impl));
        console.log("Factory:", address(factory));
    }
}
