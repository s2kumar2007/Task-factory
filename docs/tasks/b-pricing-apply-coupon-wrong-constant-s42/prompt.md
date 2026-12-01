# Bug report: Coupons misbehave at checkout

## What happens
Checkout totals are wrong for some coupon codes, and orders placed without any coupon sometimes fail.

## What I expect
No coupon leaves the amount unchanged; SAVE10 and SAVE20 take 10% and 20% off; FLAT5 takes 5.00 off but never goes below zero; unknown codes are rejected as invalid coupons.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
