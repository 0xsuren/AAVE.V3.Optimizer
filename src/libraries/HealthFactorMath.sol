// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

library HealthFactorMath {
    uint256 internal constant WAD = 1e18;
    uint256 internal constant BPS = 10000;

    function debtToRepayForTargetHF(
        uint256 totalCollateralBase,
        uint256 totalDebtBase,
        uint256 liqThreshold,
        uint256 targetHF
    ) internal pure returns (uint256) {
        uint256 ltWAD = (liqThreshold * WAD) / BPS;

        uint256 num = (targetHF * totalDebtBase / WAD) -
            (totalCollateralBase * ltWAD / WAD);
        uint256 den = targetHF - ltWAD;

        if (den == 0 || num == 0) return 0;

        uint256 result = (num * WAD) / den;

        uint256 maxRepay = totalDebtBase / 2;
        return result > maxRepay ? maxRepay : result;
    }

    function baseToToken(
        uint256 amountBase,
        uint256 priceBase,
        uint8 tokenDecimals
    ) internal pure returns (uint256) {
        if (priceBase == 0) return 0;
        return (amountBase * (10 ** tokenDecimals)) / priceBase;
    }
}
