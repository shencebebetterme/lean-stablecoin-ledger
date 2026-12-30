// SPDX-License-Identifier: Apache-2.0
pragma solidity 0.8.35;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

/// Local integration fixture. A single transaction pays two distinct checkouts.
contract BatchCheckout {
    function pay(IERC20 token, address first, address second, uint256 units) external {
        require(token.transferFrom(msg.sender, first, units));
        require(token.transferFrom(msg.sender, second, units));
    }
}
