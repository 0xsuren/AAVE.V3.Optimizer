// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../interfaces/IAaveV3Pool.sol";
import "../interfaces/IAaveOracle.sol";
import "../interfaces/ISwapRouter.sol";
import "../interfaces/IRewardsController.sol";
import "../interfaces/IERC20.sol";
import "../interfaces/IWETH.sol";
import "../interfaces/IFlashLoanSimpleReceiver.sol";
import "../libraries/SafeTransfer.sol";
import "../libraries/HealthFactorMath.sol";
import "../periphery/FeeManager.sol";

/// @title SmartVault
/// @notice User-specific Aave wrapper with protection, leverage, swaps, and automation.
contract SmartVault is IFlashLoanSimpleReceiver {
    using SafeTransfer for address;
    using HealthFactorMath for uint256;

    enum ActionType {
        LEVERAGE,
        DELEVERAGE,
        COLLATERAL_SWAP,
        DEBT_SWAP
    }

    IAaveV3Pool public constant POOL = IAaveV3Pool(0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2);
    IAaveOracle public constant ORACLE = IAaveOracle(0x54586bE62E3c3580375aE3723C145253060Ca0C2);
    ISwapRouter public constant ROUTER = ISwapRouter(0xE592427A0AEce92De3Edee1F18E0157C05861564);
    IRewardsController public constant REWARDS = IRewardsController(0x8164Cc65827dcFe994AB23944CBC90e0aa80bFcb);
    address public constant WETH = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;

    uint256 public constant MAX_FEE_BPS = 100; // 1%
    uint256 public constant PROTECTION_FEE_BPS = 50; // 0.5%
    uint256 public constant LEVERAGE_FEE_BPS = 10; // 0.1%
    uint256 public constant SWAP_FEE_BPS = 20; // 0.2%
    uint256 public constant BOOST_FEE_BPS = 5; // 0.05%
    uint256 public constant BPS = 10000;

    uint256 public constant MIN_HF_AFTER_ACTION = 1.05e18;
    uint256 public constant MAX_LEVERAGE_FACTOR = 50000; // 5x
    uint256 public constant DEFAULT_TRIGGER_HF = 1.05e18;
    uint256 public constant DEFAULT_TARGET_HF = 1.30e18;

    address public owner;
    address public bot;
    address public feeManager;
    bool public initialized;

    bool public protectionEnabled;
    uint256 public triggerHF;
    uint256 public targetHF;

    address public slAsset;
    uint256 public stopLossPrice;
    uint256 public takeProfitPrice;

    uint256 public totalProtections;
    uint256 public totalLeverages;
    uint256 public totalDeleverages;
    uint256 public totalSwaps;
    uint256 public totalFeesPaid;
    uint256 public totalSaved;

    bool private _inFlashLoan;
    uint256 private _entered;

    event Initialized(address indexed owner, address bot, address feeManager);
    event Deposited(address indexed asset, uint256 amount);
    event Borrowed(address indexed asset, uint256 amount);
    event Repaid(address indexed asset, uint256 amount);
    event Withdrawn(address indexed asset, uint256 amount);

    event ProtectionExecuted(
        address indexed collateral,
        address indexed debt,
        uint256 collateralSold,
        uint256 debtRepaid,
        uint256 fee,
        uint256 oldHF,
        uint256 newHF
    );
    event LeverageExecuted(
        address indexed collateral,
        address indexed debt,
        uint256 factor,
        uint256 totalPosition,
        uint256 fee
    );
    event DeleverageExecuted(
        address indexed collateral,
        address indexed debt,
        uint256 debtRepaid,
        uint256 collateralReleased,
        uint256 fee
    );
    event CollateralSwapped(
        address indexed oldCol,
        address indexed newCol,
        uint256 amountSwapped,
        uint256 fee
    );
    event DebtSwapped(
        address indexed oldDebt,
        address indexed newDebt,
        uint256 amountSwapped,
        uint256 fee
    );
    event StopLossTriggered(address indexed asset, uint256 price);
    event TakeProfitTriggered(address indexed asset, uint256 price);
    event AutoCompounded(address indexed reward, uint256 amount, address indexed reinvestedAs);
    event BoostedPosition(address indexed collateral, address indexed debt, uint256 supplied, uint256 borrowed);

    modifier onlyOwner() {
        require(msg.sender == owner, "!OWNER");
        _;
    }

    modifier onlyBot() {
        require(msg.sender == bot, "!BOT");
        _;
    }

    modifier onlyOwnerOrBot() {
        require(msg.sender == owner || msg.sender == bot, "!AUTH");
        _;
    }

    modifier nonReentrant() {
        require(!_inFlashLoan, "REENTRANT");
        require(_entered == 0, "REENTRANT");
        _entered = 1;
        _;
        _entered = 0;
    }

    function initialize(address _owner, address _bot, address _feeManager) external {
        require(!initialized, "ALREADY_INIT");
        require(_owner != address(0), "ZERO_OWNER");
        owner = _owner;
        bot = _bot;
        feeManager = _feeManager;
        protectionEnabled = true;
        triggerHF = DEFAULT_TRIGGER_HF;
        targetHF = DEFAULT_TARGET_HF;
        initialized = true;
        emit Initialized(_owner, _bot, _feeManager);
    }

    function deposit(address asset, uint256 amount) external onlyOwner nonReentrant {
        asset.safeTransferFrom(msg.sender, address(this), amount);
        asset.forceApprove(address(POOL), amount);
        POOL.supply(asset, amount, address(this), 0);
        emit Deposited(asset, amount);
    }

    function borrow(address asset, uint256 amount) external onlyOwner nonReentrant {
        POOL.borrow(asset, amount, 2, 0, address(this));
        _ensureHealthy();
        asset.safeTransfer(owner, amount);
        emit Borrowed(asset, amount);
    }

    function repay(address asset, uint256 amount) external onlyOwner nonReentrant {
        asset.safeTransferFrom(msg.sender, address(this), amount);
        asset.forceApprove(address(POOL), amount);
        POOL.repay(asset, amount, 2, address(this));
        emit Repaid(asset, amount);
    }

    function withdraw(address asset, uint256 amount) external onlyOwner nonReentrant {
        POOL.withdraw(asset, amount, address(this));
        (, uint256 debt,,,,) = POOL.getUserAccountData(address(this));
        if (debt > 0) _ensureHealthy();
        asset.safeTransfer(owner, amount);
        emit Withdrawn(asset, amount);
    }

    function executeProtection(
        address collateralAsset,
        address debtAsset,
        uint256 collateralToSell,
        uint256 minDebtOut,
        uint24 swapFee
    ) external onlyBot nonReentrant {
        require(protectionEnabled, "DISABLED");

        (,,,,, uint256 oldHF) = POOL.getUserAccountData(address(this));
        require(oldHF < triggerHF, "SAFE");
        require(oldHF > 0, "EMPTY");

        uint256 withdrawn = POOL.withdraw(collateralAsset, collateralToSell, address(this));

        uint256 debtReceived = _swap(collateralAsset, debtAsset, withdrawn, minDebtOut, swapFee);

        uint256 volumeUSD = _valueInBase(debtAsset, debtReceived);
        uint256 fee = _computeFeeToken(debtAsset, volumeUSD, FeeManager.Service.PROTECTION);
        if (fee > debtReceived) fee = debtReceived;
        uint256 repayAmt = debtReceived - fee;

        debtAsset.forceApprove(address(POOL), repayAmt);
        POOL.repay(debtAsset, repayAmt, 2, address(this));

        _collectFeeToken(debtAsset, fee, FeeManager.Service.PROTECTION, volumeUSD);

        (,,,,, uint256 newHF) = POOL.getUserAccountData(address(this));
        require(newHF > oldHF, "NOT_IMPROVED");

        totalProtections++;
        uint256 saved = (repayAmt * 500 / BPS) > fee ? (repayAmt * 500 / BPS) - fee : 0;
        totalSaved += saved;

        emit ProtectionExecuted(collateralAsset, debtAsset, withdrawn, repayAmt, fee, oldHF, newHF);
    }

    function executeLeverage(
        address collateralAsset,
        address debtAsset,
        uint256 principalAmount,
        uint256 leverageFactor,
        uint256 minAmountOut,
        uint24 swapFee
    ) external onlyOwner nonReentrant {
        require(leverageFactor >= BPS && leverageFactor <= MAX_LEVERAGE_FACTOR, "BAD_FACTOR");

        uint256 colPrice = ORACLE.getAssetPrice(collateralAsset);
        uint256 debtPrice = ORACLE.getAssetPrice(debtAsset);
        uint8 colDec = IERC20(collateralAsset).decimals();
        uint8 debtDec = IERC20(debtAsset).decimals();

        uint256 principalUSD = (principalAmount * colPrice) / (10 ** colDec);
        uint256 targetPositionUSD = (principalUSD * leverageFactor) / BPS;
        uint256 flashAmountUSD = targetPositionUSD - principalUSD;
        uint256 flashAmount = (flashAmountUSD * (10 ** debtDec)) / debtPrice;

        collateralAsset.safeTransferFrom(msg.sender, address(this), principalAmount);

        bytes memory params = abi.encode(
            ActionType.LEVERAGE,
            collateralAsset,
            debtAsset,
            minAmountOut,
            swapFee,
            leverageFactor
        );

        _inFlashLoan = true;
        POOL.flashLoanSimple(address(this), debtAsset, flashAmount, params, 0);
        _inFlashLoan = false;

        _ensureHealthy();
        totalLeverages++;

        (uint256 totalCol,,,,,) = POOL.getUserAccountData(address(this));
        uint256 volumeUSD = _valueInBase(debtAsset, flashAmount);
        uint256 fee = _computeFeeToken(debtAsset, volumeUSD, FeeManager.Service.LEVERAGE);

        emit LeverageExecuted(collateralAsset, debtAsset, leverageFactor, totalCol, fee);
    }

    function executeDeleverage(
        address collateralAsset,
        address debtAsset,
        uint256 debtToRepay,
        uint256 minCollateralOut,
        uint24 swapFee
    ) external onlyOwner nonReentrant {
        if (debtToRepay == 0) {
            (, uint256 totalDebt,,,,) = POOL.getUserAccountData(address(this));
            uint256 debtPrice = ORACLE.getAssetPrice(debtAsset);
            uint8 debtDec = IERC20(debtAsset).decimals();
            debtToRepay = (totalDebt * (10 ** debtDec)) / debtPrice;
            debtToRepay = (debtToRepay * 10100) / BPS;
        }

        bytes memory params = abi.encode(
            ActionType.DELEVERAGE,
            collateralAsset,
            debtAsset,
            minCollateralOut,
            swapFee,
            uint256(0)
        );

        _inFlashLoan = true;
        POOL.flashLoanSimple(address(this), debtAsset, debtToRepay, params, 0);
        _inFlashLoan = false;

        totalDeleverages++;
        emit DeleverageExecuted(collateralAsset, debtAsset, debtToRepay, 0, 0);
    }

    function executeCollateralSwap(
        address oldCollateral,
        address newCollateral,
        uint256 amount,
        uint256 minNewColOut,
        uint24 swapFee
    ) external onlyOwner nonReentrant {
        uint256 oldPrice = ORACLE.getAssetPrice(oldCollateral);
        uint256 newPrice = ORACLE.getAssetPrice(newCollateral);
        uint8 newDec = IERC20(newCollateral).decimals();
        uint8 oldDec = IERC20(oldCollateral).decimals();

        uint256 flashAmount = (amount * oldPrice * (10 ** newDec)) / (newPrice * (10 ** oldDec));
        flashAmount = (flashAmount * 10100) / BPS;

        bytes memory params = abi.encode(
            ActionType.COLLATERAL_SWAP,
            oldCollateral,
            newCollateral,
            minNewColOut,
            swapFee,
            amount
        );

        _inFlashLoan = true;
        POOL.flashLoanSimple(address(this), newCollateral, flashAmount, params, 0);
        _inFlashLoan = false;

        _ensureHealthy();
        totalSwaps++;
        emit CollateralSwapped(oldCollateral, newCollateral, amount, 0);
    }

    function executeDebtSwap(
        address oldDebt,
        address newDebt,
        uint256 oldDebtAmount,
        uint256 minNewDebtOut,
        uint24 swapFee
    ) external onlyOwner nonReentrant {
        uint256 oldPrice = ORACLE.getAssetPrice(oldDebt);
        uint256 newPrice = ORACLE.getAssetPrice(newDebt);
        uint8 newDec = IERC20(newDebt).decimals();
        uint8 oldDec = IERC20(oldDebt).decimals();

        uint256 flashAmount = (oldDebtAmount * oldPrice * (10 ** newDec)) / (newPrice * (10 ** oldDec));
        flashAmount = (flashAmount * 10200) / BPS;

        bytes memory params = abi.encode(
            ActionType.DEBT_SWAP,
            oldDebt,
            newDebt,
            minNewDebtOut,
            swapFee,
            oldDebtAmount
        );

        _inFlashLoan = true;
        POOL.flashLoanSimple(address(this), newDebt, flashAmount, params, 0);
        _inFlashLoan = false;

        _ensureHealthy();
        totalSwaps++;
        emit DebtSwapped(oldDebt, newDebt, oldDebtAmount, 0);
    }

    function executeStopLoss(
        address collateralAsset,
        address debtAsset,
        uint256 minOut,
        uint24 swapFee
    ) external onlyBot nonReentrant {
        require(stopLossPrice > 0, "SL_NOT_SET");
        uint256 currentPrice = ORACLE.getAssetPrice(slAsset);
        require(currentPrice <= stopLossPrice, "SL_NOT_TRIGGERED");

        _fullClose(collateralAsset, debtAsset, minOut, swapFee);
        stopLossPrice = 0;
        emit StopLossTriggered(slAsset, currentPrice);
    }

    function executeTakeProfit(
        address collateralAsset,
        address debtAsset,
        uint256 minOut,
        uint24 swapFee
    ) external onlyBot nonReentrant {
        require(takeProfitPrice > 0, "TP_NOT_SET");
        uint256 currentPrice = ORACLE.getAssetPrice(slAsset);
        require(currentPrice >= takeProfitPrice, "TP_NOT_TRIGGERED");

        _fullClose(collateralAsset, debtAsset, minOut, swapFee);
        takeProfitPrice = 0;
        emit TakeProfitTriggered(slAsset, currentPrice);
    }

    function executeAutoCompound(
        address[] calldata aTokens,
        address rewardToken,
        address reinvestAsset,
        uint256 minReinvestOut,
        uint24 swapFee
    ) external onlyOwnerOrBot nonReentrant {
        require(rewardToken != address(0), "INVALID_REWARD");

        (address[] memory rewards, uint256[] memory amounts) =
            REWARDS.claimAllRewards(aTokens, address(this));

        uint256 rewardAmount = 0;
        for (uint256 i = 0; i < rewards.length; i++) {
            if (rewards[i] == rewardToken) {
                rewardAmount = amounts[i];
                break;
            }
        }
        require(rewardAmount > 0, "NO_REWARDS");

        uint256 reinvestAmount = rewardToken == reinvestAsset
            ? rewardAmount
            : _swap(rewardToken, reinvestAsset, rewardAmount, minReinvestOut, swapFee);

        uint256 volumeUSD = _valueInBase(reinvestAsset, reinvestAmount);
        uint256 fee = _computeFeeToken(reinvestAsset, volumeUSD, FeeManager.Service.AUTO_COMPOUND);
        if (fee > reinvestAmount) fee = reinvestAmount;
        uint256 supplyAmount = reinvestAmount - fee;

        reinvestAsset.forceApprove(address(POOL), supplyAmount);
        POOL.supply(reinvestAsset, supplyAmount, address(this), 0);

        _collectFeeToken(reinvestAsset, fee, FeeManager.Service.AUTO_COMPOUND, volumeUSD);

        emit AutoCompounded(rewardToken, reinvestAmount, reinvestAsset);
    }

    function boost(
        address supplyAsset,
        uint256 supplyAmount,
        address borrowAsset,
        uint256 borrowAmount
    ) external onlyOwner nonReentrant {
        supplyAsset.safeTransferFrom(msg.sender, address(this), supplyAmount);
        supplyAsset.forceApprove(address(POOL), supplyAmount);
        POOL.supply(supplyAsset, supplyAmount, address(this), 0);

        if (borrowAmount > 0) {
            POOL.borrow(borrowAsset, borrowAmount, 2, 0, address(this));
            _ensureHealthy();

            uint256 volumeUSD = _valueInBase(borrowAsset, borrowAmount);
            uint256 fee = _computeFeeToken(borrowAsset, volumeUSD, FeeManager.Service.BOOST);
            if (fee > borrowAmount) fee = borrowAmount;

            uint256 payout = borrowAmount - fee;
            if (payout > 0) borrowAsset.safeTransfer(owner, payout);
            _collectFeeToken(borrowAsset, fee, FeeManager.Service.BOOST, volumeUSD);
        }

        emit BoostedPosition(supplyAsset, borrowAsset, supplyAmount, borrowAmount);
    }

    function boostWithETH(address borrowAsset, uint256 borrowAmount) external payable onlyOwner nonReentrant {
        require(msg.value > 0, "NO_ETH");
        IWETH(WETH).deposit{value: msg.value}();

        WETH.forceApprove(address(POOL), msg.value);
        POOL.supply(WETH, msg.value, address(this), 0);

        if (borrowAmount > 0) {
            POOL.borrow(borrowAsset, borrowAmount, 2, 0, address(this));
            _ensureHealthy();

            uint256 volumeUSD = _valueInBase(borrowAsset, borrowAmount);
            uint256 fee = _computeFeeToken(borrowAsset, volumeUSD, FeeManager.Service.BOOST);
            if (fee > borrowAmount) fee = borrowAmount;

            uint256 payout = borrowAmount - fee;
            if (payout > 0) borrowAsset.safeTransfer(owner, payout);
            _collectFeeToken(borrowAsset, fee, FeeManager.Service.BOOST, volumeUSD);
        }

        emit BoostedPosition(WETH, borrowAsset, msg.value, borrowAmount);
    }

    struct BoostAction {
        address asset;
        uint256 amount;
        bool isSupply;
    }

    function executeMultiBoost(BoostAction[] calldata actions) external onlyOwner nonReentrant {
        for (uint256 i = 0; i < actions.length; i++) {
            if (actions[i].isSupply) {
                actions[i].asset.safeTransferFrom(msg.sender, address(this), actions[i].amount);
                actions[i].asset.forceApprove(address(POOL), actions[i].amount);
                POOL.supply(actions[i].asset, actions[i].amount, address(this), 0);
            } else {
                POOL.borrow(actions[i].asset, actions[i].amount, 2, 0, address(this));
                actions[i].asset.safeTransfer(owner, actions[i].amount);
            }
        }

        _ensureHealthy();
    }

    function executeOperation(
        address flashAsset,
        uint256 flashAmount,
        uint256 premium,
        address initiator,
        bytes calldata params
    ) external override returns (bool) {
        require(msg.sender == address(POOL), "!POOL");
        require(initiator == address(this), "!SELF");

        (
            ActionType action,
            address assetA,
            address assetB,
            uint256 minAmountOut,
            uint24 swapFee,
            uint256 extraParam
        ) = abi.decode(params, (ActionType, address, address, uint256, uint24, uint256));

        uint256 totalOwed = flashAmount + premium;

        if (action == ActionType.LEVERAGE) {
            _swap(flashAsset, assetA, flashAmount, minAmountOut, swapFee);

            uint256 totalCol = IERC20(assetA).balanceOf(address(this));
            assetA.forceApprove(address(POOL), totalCol);
            POOL.supply(assetA, totalCol, address(this), 0);

            uint256 volumeUSD = _valueInBase(flashAsset, flashAmount);
            uint256 fee = _computeFeeToken(flashAsset, volumeUSD, FeeManager.Service.LEVERAGE);
            uint256 borrowNeeded = totalOwed + fee;
            POOL.borrow(flashAsset, borrowNeeded, 2, 0, address(this));

            _collectFeeToken(flashAsset, fee, FeeManager.Service.LEVERAGE, volumeUSD);
        } else if (action == ActionType.DELEVERAGE) {
            flashAsset.forceApprove(address(POOL), flashAmount);
            POOL.repay(flashAsset, flashAmount, 2, address(this));

            (uint256 colBase,,,,,) = POOL.getUserAccountData(address(this));
            uint256 colPrice = ORACLE.getAssetPrice(assetA);
            uint8 colDec = IERC20(assetA).decimals();
            uint256 maxWithdraw = (colBase * (10 ** colDec)) / colPrice;
            maxWithdraw = (maxWithdraw * 9900) / BPS;

            uint256 withdrawn = POOL.withdraw(assetA, maxWithdraw, address(this));

            uint256 debtReceived = _swap(assetA, flashAsset, withdrawn, minAmountOut, swapFee);

            uint256 volumeUSD = _valueInBase(flashAsset, flashAmount);
            uint256 fee = _computeFeeToken(flashAsset, volumeUSD, FeeManager.Service.DELEVERAGE);
            uint256 available = debtReceived > totalOwed ? debtReceived - totalOwed : 0;
            if (fee > available) fee = available;

            _collectFeeToken(flashAsset, fee, FeeManager.Service.DELEVERAGE, volumeUSD);

            uint256 remaining = IERC20(flashAsset).balanceOf(address(this)) - totalOwed;
            if (remaining > 0) flashAsset.safeTransfer(owner, remaining);
        } else if (action == ActionType.COLLATERAL_SWAP) {
            flashAsset.forceApprove(address(POOL), flashAmount);
            POOL.supply(flashAsset, flashAmount, address(this), 0);

            uint256 withdrawn = POOL.withdraw(assetA, extraParam, address(this));
            uint256 newColReceived = _swap(assetA, flashAsset, withdrawn, minAmountOut, swapFee);

            uint256 volumeUSD = _valueInBase(assetA, extraParam);
            uint256 fee = _computeFeeToken(flashAsset, volumeUSD, FeeManager.Service.COLLATERAL_SWAP);
            uint256 available = newColReceived > totalOwed ? newColReceived - totalOwed : 0;
            if (fee > available) fee = available;
            _collectFeeToken(flashAsset, fee, FeeManager.Service.COLLATERAL_SWAP, volumeUSD);
        } else if (action == ActionType.DEBT_SWAP) {
            uint256 oldDebtReceived = _swap(flashAsset, assetA, flashAmount, minAmountOut, swapFee);

            assetA.forceApprove(address(POOL), oldDebtReceived);
            POOL.repay(assetA, oldDebtReceived, 2, address(this));

            uint256 volumeUSD = _valueInBase(assetA, extraParam);
            uint256 fee = _computeFeeToken(flashAsset, volumeUSD, FeeManager.Service.DEBT_SWAP);
            uint256 borrowNeeded = totalOwed + fee;
            POOL.borrow(flashAsset, borrowNeeded, 2, 0, address(this));

            _collectFeeToken(flashAsset, fee, FeeManager.Service.DEBT_SWAP, volumeUSD);
        }

        flashAsset.forceApprove(address(POOL), totalOwed);
        return true;
    }

    function setProtection(bool enabled, uint256 newTrigger, uint256 newTarget) external onlyOwner {
        require(newTrigger >= 1.01e18 && newTrigger <= 1.50e18, "BAD_TRIGGER");
        require(newTarget > newTrigger && newTarget <= 2.50e18, "BAD_TARGET");
        protectionEnabled = enabled;
        triggerHF = newTrigger;
        targetHF = newTarget;
    }

    function setStopLoss(address asset, uint256 price) external onlyOwner {
        slAsset = asset;
        stopLossPrice = price;
    }

    function setTakeProfit(address asset, uint256 price) external onlyOwner {
        slAsset = asset;
        takeProfitPrice = price;
    }

    function updateBot(address newBot) external onlyOwner {
        require(newBot != address(0), "INVALID_BOT");
        bot = newBot;
    }

    function updateFeeManager(address newFeeManager) external onlyOwner {
        feeManager = newFeeManager;
    }

    function getHealthFactor() external view returns (uint256) {
        (,,,,, uint256 hf) = POOL.getUserAccountData(address(this));
        return hf;
    }

    function getPosition() external view returns (
        uint256 collateral,
        uint256 debt,
        uint256 available,
        uint256 liqThreshold,
        uint256 ltv,
        uint256 hf
    ) {
        return POOL.getUserAccountData(address(this));
    }

    function getStats() external view returns (
        uint256,
        uint256,
        uint256,
        uint256,
        uint256,
        uint256
    ) {
        return (
            totalProtections,
            totalLeverages,
            totalDeleverages,
            totalSwaps,
            totalFeesPaid,
            totalSaved
        );
    }

    function emergencyWithdraw(address asset) external onlyOwner {
        uint256 withdrawn = POOL.withdraw(asset, type(uint256).max, owner);
        emit Withdrawn(asset, withdrawn);
    }

    function rescueTokens(address token) external onlyOwner {
        uint256 bal = IERC20(token).balanceOf(address(this));
        if (bal > 0) token.safeTransfer(owner, bal);
    }

    receive() external payable {}

    function _swap(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minOut,
        uint24 poolFee
    ) internal returns (uint256) {
        tokenIn.forceApprove(address(ROUTER), amountIn);
        return ROUTER.exactInputSingle(
            ISwapRouter.ExactInputSingleParams({
                tokenIn: tokenIn,
                tokenOut: tokenOut,
                fee: poolFee,
                recipient: address(this),
                amountIn: amountIn,
                amountOutMinimum: minOut,
                sqrtPriceLimitX96: 0
            })
        );
    }

    function _collectFeeToken(
        address token,
        uint256 amount,
        FeeManager.Service service,
        uint256 volumeUSD
    ) internal {
        if (amount == 0) return;
        if (feeManager == address(0)) return;
        token.forceApprove(feeManager, amount);
        FeeManager(feeManager).collectFee(token, amount, service, volumeUSD);
        totalFeesPaid += amount;
    }

    function _computeFeeToken(
        address token,
        uint256 volumeUSD,
        FeeManager.Service service
    ) internal view returns (uint256) {
        uint256 feeBPS;
        if (feeManager != address(0)) {
            (feeBPS, ) = FeeManager(feeManager).calculateFee(address(this), service, volumeUSD);
        } else {
            feeBPS = _fallbackFeeBps(service);
        }
        if (feeBPS == 0) return 0;
        if (feeBPS > MAX_FEE_BPS) feeBPS = MAX_FEE_BPS;
        uint256 feeUSD = (volumeUSD * feeBPS) / BPS;
        return _tokenFromBase(token, feeUSD);
    }

    function _fallbackFeeBps(FeeManager.Service service) internal pure returns (uint256) {
        if (service == FeeManager.Service.PROTECTION) return PROTECTION_FEE_BPS;
        if (service == FeeManager.Service.LEVERAGE) return LEVERAGE_FEE_BPS;
        if (service == FeeManager.Service.DELEVERAGE) return LEVERAGE_FEE_BPS;
        if (service == FeeManager.Service.COLLATERAL_SWAP) return SWAP_FEE_BPS;
        if (service == FeeManager.Service.DEBT_SWAP) return SWAP_FEE_BPS;
        if (service == FeeManager.Service.STOP_LOSS) return SWAP_FEE_BPS;
        if (service == FeeManager.Service.TAKE_PROFIT) return SWAP_FEE_BPS;
        if (service == FeeManager.Service.AUTO_COMPOUND) return LEVERAGE_FEE_BPS;
        if (service == FeeManager.Service.BOOST) return BOOST_FEE_BPS;
        return 0;
    }

    function _valueInBase(address token, uint256 amount) internal view returns (uint256) {
        uint256 price = ORACLE.getAssetPrice(token);
        uint8 dec = IERC20(token).decimals();
        if (price == 0) return 0;
        return (amount * price) / (10 ** dec);
    }

    function _tokenFromBase(address token, uint256 amountBase) internal view returns (uint256) {
        uint256 price = ORACLE.getAssetPrice(token);
        uint8 dec = IERC20(token).decimals();
        return HealthFactorMath.baseToToken(amountBase, price, dec);
    }

    function _ensureHealthy() internal view {
        (, uint256 debt,,,, uint256 hf) = POOL.getUserAccountData(address(this));
        if (debt > 0) {
            require(hf >= MIN_HF_AFTER_ACTION, "UNSAFE_HF");
        }
    }

    function _fullClose(
        address col,
        address debt,
        uint256 minOut,
        uint24 swapFee
    ) internal {
        (, uint256 totalDebt,,,,) = POOL.getUserAccountData(address(this));
        uint256 debtPrice = ORACLE.getAssetPrice(debt);
        uint8 debtDec = IERC20(debt).decimals();
        uint256 debtTokenAmount = (totalDebt * (10 ** debtDec)) / debtPrice;
        debtTokenAmount = (debtTokenAmount * 10100) / BPS;

        bytes memory params = abi.encode(
            ActionType.DELEVERAGE,
            col,
            debt,
            minOut,
            swapFee,
            uint256(0)
        );

        _inFlashLoan = true;
        POOL.flashLoanSimple(address(this), debt, debtTokenAmount, params, 0);
        _inFlashLoan = false;
    }
}
