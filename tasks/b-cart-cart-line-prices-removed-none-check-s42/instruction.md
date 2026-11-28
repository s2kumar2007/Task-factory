# Bug report: Cart pricing breaks for unknown products

## What happens
Pricing a cart that contains a product missing from the catalogue crashes with a confusing error instead of a clear shop error.

## What I expect
Known products produce (unit price, quantity) lines ordered by SKU; unknown products raise a shop error.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
