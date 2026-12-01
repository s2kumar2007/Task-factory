# Bug report: Adding items to the cart gives wrong quantities

## What happens
Quantities in the cart are sometimes off, and adding zero or negative quantities is accepted.

## What I expect
Adding an item puts exactly that quantity in the cart (default 1) and adds to existing quantities; quantities of 0 or less are rejected.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
