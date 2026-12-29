# Changelog — dotmac-service-changes

## The step waits for the customers' addresses (unreleased, not run)

- D-2576: sch_0002 asks the database for `customer_catalog.v1` before it points at a
  customer's address. Corrected in place: never released.

## The open days are the company's (unreleased, not tested)

- D-1874: an installed day said by staff is kept at the company's midnight. New
  records only.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: installed_on. In a
  company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: move_fee. Only
  new figures; none already agreed, stored or posted changes.

## A move with a fee is carried out while charging is on (unreleased, not tested)

- D-1834: asking the fee ended in an error (no audience said), so the move was
  undone and waited. Nothing changes while charging is off.

## The moving fee and a switch pressed again (unreleased, not tested)

- The fee is not saved where charging was switched off and on again meanwhile.

## Asks customers for the chosen address (unreleased, not tested)

## Off means off (unreleased, not tested)

- D-1537: a moving fee is not asked while charging is being switched off.

## One order of locks (unreleased, not tested)

Agreeing and carrying out a request hold its service's subscription before the
request (D-1319); `ServicesSide.hold_subscription`.

## Unreleased

- A move heard of late is done on the day its visit finished (not tested).

- Agreeing a move with a fee holds the subscription until the save, so a handover at the same moment is either waited for or seen (D-1295; not tested).
- A moving fee asked and not finished, or a move with a fee agreed, holds the handover of the service's charging; a move asked where the service is charged elsewhere has no fee here and says so (D-1269; not tested).

- A take-over calls off the former customer's open requests.
- A request whose service is another customer's by now is cancelled, not
  carried out; the services side answers `owner_of`.

## 0.1.0a2 — unreleased

- The setting has a page (not tested).
- A change request names the customer and the service, shows what is charged or
  credited before it is agreed, and is one per service (`sch_0002`).
- A customer sends their own in the portal and agrees or cancels; staff use the
  same commands. A price that moved is shown and agreed again.
- A job carries out agreed changes on their day, waits while the service is held
  or not paid, and keeps where a request stands.
- Needs `dotmac-customers`.

## 0.1.0a1 — 2026-08-22

- Extracts Sub's `SubscriptionChangeRequest` boundary
  (`app/models/subscription_change.py`, `app/services/subscription_change_execution.py`).
- Keeps Sub's confirmation-key idempotency so a double-submitted change opens
  one request.
- Replaces the per-collaborator nullable FK columns with typed append-only
  checkpoints carrying domain, evidence reference, facts and observation time.
- Enforces the execution chain in one place: `advance_execution` accepts only
  the next declared state, or an explicit failure.
- Creates two directly tenant-scoped, forced-RLS tables.
