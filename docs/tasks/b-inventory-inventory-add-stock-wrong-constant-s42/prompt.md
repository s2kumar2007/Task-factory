# Bug report: Receiving stock produces wrong counts

## What happens
After receiving a delivery for a brand-new product the stock count is wrong, and zero-unit deliveries are accepted.

## What I expect
Adding stock increases the count by exactly that many units (starting from 0 for new SKUs); quantities of 0 or less are rejected.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
