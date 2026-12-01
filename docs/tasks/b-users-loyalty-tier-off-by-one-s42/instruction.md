# Bug report: Customers land in the wrong loyalty tier

## What happens
Customers with exactly 5 or 20 orders are shown the wrong tier compared with the loyalty programme rules.

## What I expect
Fewer than 5 orders is bronze, 5 to 19 is silver, 20 or more is gold.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
