// SPDX-License-Identifier: Apache-2.0
pragma solidity 0.8.35;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// Local six-decimal test asset. It has no bridge, reserve or issuer.
contract CheckoutToken is ERC20 {
    constructor() ERC20("Checkout Fixture", "LOCAL") {
        _mint(msg.sender, 10_000_000);
    }

    function decimals() public pure override returns (uint8) {
        return 6;
    }
}
