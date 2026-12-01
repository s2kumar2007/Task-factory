# Bug report: Registration creates wrong or duplicate accounts

## What happens
New accounts get unexpected ids or addresses, and the same email can sometimes register twice.

## What I expect
Emails are stored lower-case, ids count up from 1, an already registered email (any casing) or an invalid email is rejected.

## Notes
This started recently and the shop's existing test suite did not flag it. Please find the cause and fix it so that the behaviour described above is correct.
