# Changelog — dotmac-support-flows

## Asked without the table (unreleased, not tested)

- Tickets and teams are asked of their owners, their tables are no longer read.

## Names asked at the front door (unreleased, not tested)

- Files, imports, forms and document-rendering names come from the owner's
  front door. No behaviour change.

## Ticketing is loaded without its messages (unreleased, not tested)

- Asks `dotmac_ticketing.screens.ports` (and `screens.points`), not
  `screens.notices`; `ports` hands `recipient_of` on from `screens.told`, so
  no further file of ticketing is reached into. No behaviour change.

## Data that holds no money says so (unreleased, not tested)

- D-1717.

## Unreleased

- A finished ticket is not told of as waiting (D-1684, not tested).

- A ticket made, moved, at risk and late are offered on the Escalations page
  (D-1447).

- Asking for confirmation without the app's address set says so instead of
  failing (not tested).

- Says how much open work people hold, for trying a rule (not tested).

- 0 hours for one priority promises nothing instead of falling back to the
  category's hours (not tested).
- A change of a category's ticks reaches its waiting tickets; hours of one category that can't be applied stop nothing else. (not tested)
- Waiting for the customer stops the clock; changing a category no longer retires its hours. (not tested)
- Ticket deadlines count by a company calendar (setting).

- A deleted ticket's alerts wait for its restore, and its rating request is
  withdrawn.


## 0.1.0a1 — unreleased

- Contracts, `TicketFlow` (rules, clocks, escalations, rating, wake) and the
  lock-order test. Loads and runs on kernel 0.1.0a107. Not installed anywhere.

- Rule reruns on any staff update; a person's choice kept in every save;
  `run_due`, reads, bulk rerun; place codes carry levels; retries check the
  ticket first and stop after a set number of attempts.
