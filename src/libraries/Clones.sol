// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

library Clones {
    function clone(address implementation) internal returns (address instance) {
        assembly ("memory-safe") {
            let ptr := mload(0x40)
            mstore(
                ptr,
                or(
                    shr(0xe8, shl(0x60, implementation)),
                    0x3d602d80600a3d3981f3363d3d373d3d3d363d73
                )
            )
            mstore(add(ptr, 0x14), shl(0x60, implementation))
            mstore(add(ptr, 0x28), 0x5af43d82803e903d91602b57fd5bf3)
            instance := create(0, add(ptr, 0x09), 0x37)
        }
        require(instance != address(0), "CLONE_FAILED");
    }

    function cloneDeterministic(address implementation, bytes32 salt)
        internal
        returns (address instance)
    {
        assembly ("memory-safe") {
            let ptr := mload(0x40)
            mstore(
                ptr,
                or(
                    shr(0xe8, shl(0x60, implementation)),
                    0x3d602d80600a3d3981f3363d3d373d3d3d363d73
                )
            )
            mstore(add(ptr, 0x14), shl(0x60, implementation))
            mstore(add(ptr, 0x28), 0x5af43d82803e903d91602b57fd5bf3)
            instance := create2(0, add(ptr, 0x09), 0x37, salt)
        }
        require(instance != address(0), "CLONE_FAILED");
    }

    function predictDeterministicAddress(
        address implementation,
        bytes32 salt,
        address deployer
    ) internal pure returns (address predicted) {
        bytes32 bytecodeHash = keccak256(
            abi.encodePacked(
                bytes10(0x3d602d80600a3d3981f3),
                bytes10(0x363d3d373d3d3d363d73),
                implementation,
                bytes15(0x5af43d82803e903d91602b57fd5bf3)
            )
        );
        predicted = address(
            uint160(
                uint256(
                    keccak256(abi.encodePacked(bytes1(0xff), deployer, salt, bytecodeHash))
                )
            )
        );
    }

    function predictDeterministicAddress(address implementation, bytes32 salt)
        internal
        view
        returns (address predicted)
    {
        return predictDeterministicAddress(implementation, salt, address(this));
    }
}
