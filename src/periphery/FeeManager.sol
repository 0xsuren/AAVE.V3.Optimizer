// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../interfaces/IERC20.sol";
import "../libraries/SafeTransfer.sol";

/// @title FeeManager
/// @notice Central fee accounting, discounts, referrals, and distribution.
contract FeeManager {
    using SafeTransfer for address;

    address public admin;
    address public treasury;
    address public insuranceFund;
    address public referralVault;
    address public operationsWallet;

    uint256 public constant BPS = 10000;

    enum Service {
        PROTECTION,
        LEVERAGE,
        DELEVERAGE,
        COLLATERAL_SWAP,
        DEBT_SWAP,
        STOP_LOSS,
        TAKE_PROFIT,
        AUTO_COMPOUND,
        BOOST
    }

    struct FeeConfig {
        uint256 baseBPS;
        uint256 minFeeBPS;
        uint256 maxFeeBPS;
        bool isActive;
    }

    mapping(Service => FeeConfig) public feeConfigs;

    struct DiscountTier {
        uint256 minVolumeUSD;
        uint256 discountBPS;
    }

    DiscountTier[] public discountTiers;

    mapping(address => uint256) public vaultCumulativeVolume;

    uint256 public referralShareBPS = 1000;
    mapping(address => address) public referrerOf;
    mapping(address => uint256) public referralEarnings;
    mapping(address => uint256) public referralCount;

    uint256 public treasuryShareBPS = 5000;
    uint256 public insuranceShareBPS = 2000;
    uint256 public referralPoolBPS = 1000;
    uint256 public operationsBPS = 2000;

    struct ServiceStats {
        uint256 totalCalls;
        uint256 totalVolumeUSD;
        uint256 totalFeesCollected;
    }

    mapping(Service => ServiceStats) public serviceStats;
    mapping(address => mapping(Service => uint256)) public vaultServiceUsage;

    event FeeCalculated(address indexed vault, Service indexed service, uint256 feeBPS, uint256 discountBPS);
    event FeeCollected(address indexed token, uint256 amount, Service indexed service, address indexed vault);
    event ReferralPaid(address indexed referrer, address indexed token, uint256 amount);
    event Distributed(address indexed token, uint256 treasury, uint256 insurance, uint256 referral, uint256 ops);
    event TierUpdated(uint256 index, uint256 minVolumeUSD, uint256 discountBPS);
    event FeeConfigUpdated(Service indexed service, uint256 baseBPS, uint256 minBPS, uint256 maxBPS, bool isActive);

    modifier onlyAdmin() {
        require(msg.sender == admin, "!ADMIN");
        _;
    }

    constructor(address _treasury, address _insurance, address _operations) {
        admin = msg.sender;
        treasury = _treasury;
        insuranceFund = _insurance;
        operationsWallet = _operations;
        referralVault = address(this);

        feeConfigs[Service.PROTECTION] = FeeConfig(50, 10, 100, true);
        feeConfigs[Service.LEVERAGE] = FeeConfig(10, 5, 30, true);
        feeConfigs[Service.DELEVERAGE] = FeeConfig(10, 5, 30, true);
        feeConfigs[Service.COLLATERAL_SWAP] = FeeConfig(20, 5, 50, true);
        feeConfigs[Service.DEBT_SWAP] = FeeConfig(20, 5, 50, true);
        feeConfigs[Service.STOP_LOSS] = FeeConfig(30, 10, 50, true);
        feeConfigs[Service.TAKE_PROFIT] = FeeConfig(30, 10, 50, true);
        feeConfigs[Service.AUTO_COMPOUND] = FeeConfig(10, 5, 20, true);
        feeConfigs[Service.BOOST] = FeeConfig(5, 0, 10, true);

        discountTiers.push(DiscountTier(100_000e8, 1000));
        discountTiers.push(DiscountTier(500_000e8, 2000));
        discountTiers.push(DiscountTier(1_000_000e8, 3000));
        discountTiers.push(DiscountTier(5_000_000e8, 5000));
    }

    function calculateFee(
        address vault,
        Service service,
        uint256 volumeUSD
    ) public view returns (uint256 feeBPS, uint256 feeUSD) {
        FeeConfig memory config = feeConfigs[service];
        require(config.isActive, "SERVICE_DISABLED");

        feeBPS = config.baseBPS;

        uint256 cumVolume = vaultCumulativeVolume[vault] + volumeUSD;
        uint256 discount = _getDiscountBPS(cumVolume);
        if (discount > 0) {
            uint256 reduction = (feeBPS * discount) / BPS;
            feeBPS = feeBPS > reduction ? feeBPS - reduction : config.minFeeBPS;
        }

        if (feeBPS < config.minFeeBPS) feeBPS = config.minFeeBPS;
        if (feeBPS > config.maxFeeBPS) feeBPS = config.maxFeeBPS;

        feeUSD = (volumeUSD * feeBPS) / BPS;
    }

    function _getDiscountBPS(uint256 cumulativeVolume) internal view returns (uint256 bestDiscount) {
        for (uint256 i = 0; i < discountTiers.length; i++) {
            if (cumulativeVolume >= discountTiers[i].minVolumeUSD) {
                bestDiscount = discountTiers[i].discountBPS;
            }
        }
    }

    function collectFee(address token, uint256 amount, Service service, uint256 volumeUSD) external {
        address vault = msg.sender;
        token.safeTransferFrom(vault, address(this), amount);

        vaultCumulativeVolume[vault] += volumeUSD;

        serviceStats[service].totalCalls++;
        serviceStats[service].totalVolumeUSD += volumeUSD;
        serviceStats[service].totalFeesCollected += amount;
        vaultServiceUsage[vault][service]++;

        address ref = referrerOf[vault];
        if (ref != address(0)) {
            uint256 refAmount = (amount * referralShareBPS) / BPS;
            if (refAmount > 0) {
                referralEarnings[ref] += refAmount;
                emit ReferralPaid(ref, token, refAmount);
            }
        }

        emit FeeCollected(token, amount, service, vault);
    }

    function registerReferral(address vault, address referrer) external {
        require(referrerOf[vault] == address(0), "ALREADY_REFERRED");
        require(referrer != vault, "SELF_REF");
        referrerOf[vault] = referrer;
        referralCount[referrer]++;
    }

    function claimReferralRewards(address token) external {
        uint256 earned = referralEarnings[msg.sender];
        require(earned > 0, "NO_EARNINGS");

        uint256 available = IERC20(token).balanceOf(address(this));
        uint256 payout = earned > available ? available : earned;

        referralEarnings[msg.sender] -= payout;
        token.safeTransfer(msg.sender, payout);
    }

    function distribute(address token) external {
        uint256 balance = IERC20(token).balanceOf(address(this));
        require(balance > 0, "EMPTY");

        uint256 toTreasury = (balance * treasuryShareBPS) / BPS;
        uint256 toInsurance = (balance * insuranceShareBPS) / BPS;
        uint256 toOps = (balance * operationsBPS) / BPS;
        uint256 toReferral = balance - toTreasury - toInsurance - toOps;

        token.safeTransfer(treasury, toTreasury);
        token.safeTransfer(insuranceFund, toInsurance);
        token.safeTransfer(operationsWallet, toOps);

        emit Distributed(token, toTreasury, toInsurance, toReferral, toOps);
    }

    function updateFeeConfig(
        Service service,
        uint256 baseBPS,
        uint256 minBPS,
        uint256 maxBPS,
        bool isActive
    ) external onlyAdmin {
        require(maxBPS <= 200, "FEE_TOO_HIGH");
        require(minBPS <= baseBPS && baseBPS <= maxBPS, "INVALID_RANGE");

        feeConfigs[service] = FeeConfig(baseBPS, minBPS, maxBPS, isActive);
        emit FeeConfigUpdated(service, baseBPS, minBPS, maxBPS, isActive);
    }

    function updateDiscountTier(uint256 index, uint256 minVolume, uint256 discountBPS)
        external
        onlyAdmin
    {
        require(index < discountTiers.length, "BAD_INDEX");
        require(discountBPS <= 7000, "DISCOUNT_TOO_HIGH");
        discountTiers[index] = DiscountTier(minVolume, discountBPS);
        emit TierUpdated(index, minVolume, discountBPS);
    }

    function updateDistribution(
        uint256 treasuryBPS,
        uint256 insuranceBPS,
        uint256 referralBPS,
        uint256 opsBPS
    ) external onlyAdmin {
        require(treasuryBPS + insuranceBPS + referralBPS + opsBPS == BPS, "!=100%");
        treasuryShareBPS = treasuryBPS;
        insuranceShareBPS = insuranceBPS;
        referralPoolBPS = referralBPS;
        operationsBPS = opsBPS;
    }

    function updateAdmin(address newAdmin) external onlyAdmin {
        require(newAdmin != address(0), "ZERO_ADDR");
        admin = newAdmin;
    }

    function getVaultFeeProfile(address vault)
        external
        view
        returns (
            uint256 cumulativeVolume,
            uint256 currentDiscountBPS,
            address referrer,
            uint256 protectionUsage,
            uint256 leverageUsage,
            uint256 swapUsage
        )
    {
        cumulativeVolume = vaultCumulativeVolume[vault];
        currentDiscountBPS = _getDiscountBPS(cumulativeVolume);
        referrer = referrerOf[vault];
        protectionUsage = vaultServiceUsage[vault][Service.PROTECTION];
        leverageUsage = vaultServiceUsage[vault][Service.LEVERAGE];
        swapUsage = vaultServiceUsage[vault][Service.COLLATERAL_SWAP] +
            vaultServiceUsage[vault][Service.DEBT_SWAP];
    }

    function getProtocolStats()
        external
        view
        returns (uint256 totalCalls, uint256 totalVolumeUSD, uint256 totalFees)
    {
        for (uint8 i = 0; i <= uint8(Service.BOOST); i++) {
            ServiceStats memory s = serviceStats[Service(i)];
            totalCalls += s.totalCalls;
            totalVolumeUSD += s.totalVolumeUSD;
            totalFees += s.totalFeesCollected;
        }
    }
}
