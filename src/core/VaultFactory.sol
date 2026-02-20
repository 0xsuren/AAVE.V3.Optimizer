// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "./SmartVault.sol";

/// @title VaultFactory
/// @notice Creates per-user SmartVault instances.
contract VaultFactory {
    address public immutable implementation;
    address public bot;
    address public feeManager;
    address public admin;

    mapping(address => address) public vaultOf;
    address[] public allVaults;

    event VaultCreated(address indexed user, address indexed vault);
    event BotUpdated(address indexed newBot);
    event FeeManagerUpdated(address indexed newFeeManager);

    modifier onlyAdmin() {
        require(msg.sender == admin, "!ADMIN");
        _;
    }

    constructor(address _impl, address _bot, address _feeManager) {
        require(_impl != address(0), "INVALID_IMPL");
        require(_bot != address(0), "INVALID_BOT");
        implementation = _impl;
        bot = _bot;
        feeManager = _feeManager;
        admin = msg.sender;
    }

    function createVault() external returns (address vault) {
        require(vaultOf[msg.sender] == address(0), "EXISTS");

        SmartVault vaultInstance = new SmartVault();
        vault = address(vaultInstance);

        vaultInstance.initialize(msg.sender, bot, feeManager);

        vaultOf[msg.sender] = vault;
        allVaults.push(vault);

        emit VaultCreated(msg.sender, vault);
    }

    function predictAddress(address user) external view returns (address) {
        // Deterministic prediction is not supported for direct deployments.
        user;
        return address(0);
    }

    function totalVaults() external view returns (uint256) {
        return allVaults.length;
    }

    function getAtRiskVaults(uint256 hfThreshold)
        external
        view
        returns (address[] memory result, uint256 count)
    {
        result = new address[](allVaults.length);
        for (uint256 i = 0; i < allVaults.length; i++) {
            try SmartVault(payable(allVaults[i])).getHealthFactor() returns (uint256 hf) {
                if (hf > 0 && hf < hfThreshold) {
                    result[count++] = allVaults[i];
                }
            } catch {}
        }
    }

    function updateBot(address _bot) external onlyAdmin {
        require(_bot != address(0), "INVALID_BOT");
        bot = _bot;
        emit BotUpdated(_bot);
    }

    function updateFeeManager(address _feeManager) external onlyAdmin {
        feeManager = _feeManager;
        emit FeeManagerUpdated(_feeManager);
    }

    function updateAdmin(address newAdmin) external onlyAdmin {
        require(newAdmin != address(0), "ZERO_ADDR");
        admin = newAdmin;
    }
}
