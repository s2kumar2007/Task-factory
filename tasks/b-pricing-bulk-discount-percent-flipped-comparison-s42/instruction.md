# Bug report: Bulk discount tiers are wrong

## What happens
Large orders sometimes get the wrong bulk discount: customers at the edge of a tier report paying more (or less) than the price list says.

## What I expect
Orders of 10 to 24 items get 5% off, orders of 25 or more get 10% off, smaller orders get nothing.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
