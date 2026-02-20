// SPDX-License-Identifier: UNLICENSED
pragma solidity ^0.8.13;

import {Test} from "forge-std/Test.sol";
import {Counter} from "../src/Counter.sol";

contract CounterTest is Test {
    Counter public counter;

    function setUp() public {
        counter = new Counter();
        counter.setNumber(0);
    }

    function test_Increment() public {
        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Increment counter by one");

        counter.increment();
        assertEq(counter.number(), 1);

        emit log_string("[PASS REASON]");
        emit log_string("Counter number moved from 0 to 1");
    }

    function testFuzz_SetNumber(uint256 x) public {
        emit log_string("========================================");
        emit log_string("[TEST ABOUT]");
        emit log_string("Fuzz setNumber value persistence");

        counter.setNumber(x);
        assertEq(counter.number(), x);

        emit log_string("[PASS REASON]");
        emit log_string("Counter stored the exact fuzzed input value");
    }
}
