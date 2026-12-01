# Bug report: Cancelling an order does not restore everything

## What happens
Cancelled orders do not always return their items to stock, and orders that already shipped can still be cancelled.

## What I expect
Cancelling a placed order returns all its items to stock and marks it cancelled; cancelling twice or cancelling a shipped order is rejected.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
