# Bug report: Low-stock report lists the wrong products

## What happens
The low-stock report misses products that are exactly at the warning level or includes healthy ones.

## What I expect
Products with stock at or below the threshold (default 5) are listed alphabetically; products above it are not.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
