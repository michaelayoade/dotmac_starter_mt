# Changelog — dotmac-usage-rating

## A settled month never changes (unreleased, not tested)

- That a month is settled, how and when, is kept apart from the last calculation
  (step ur_0009): a run that fails or finds no price afterwards is shown beside
  it and never opens the month again.
- A month closes on confirmed use; days not read hold up nothing and are shown on
  Months of use. A month settled at charged or nothing, or invoiced, is never rated
  higher by a run or a person (D-2045): the difference is shown; only a credit is made.
- The setting "Charge prepaid customers afterwards" is gone: prepaid is never asked.
- The bill says the quantity asked; the allowance says the month in a sentence.

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of usage credits failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## Data invoiced after use is given (unreleased, not tested)

- D-1915: also where the account pays ahead by the time of the run.
  **Widening.**

## Data bought says when it began (unreleased, not tested)

- D-1795: the charge source declares `really_began`, the order's moment, asked
  after a restore alone.

## Bought data without a payer (unreleased, not tested)

- D-1914: step `ur_0008_top_up_lapsed`: the database takes "lapsed", which it
  refused.
- D-1906: at the month's end the account the data's charge stands on is held,
  also where the payer is gone or on another account. **Narrowing:** money paid
  at that moment is not taken for data that lapses.
- With no payer left, data already invoiced is usable. **Widening.**

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _buy, _differ, _end,
  _not_past, _others_column. In a company ahead of world time, between
  midnight and one o'clock: a date of today is taken where it was refused as
  later than today (wider), and what ended yesterday counts as ended
  (narrower). Stored moments and days already stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: owed. Only new
  figures; none already agreed, stored or posted changes.

## Bought data whose month is over is not charged (unreleased, not tested)

- D-1852: data not paid (prepaid) or invoiced (postpaid) by the end of the
  company's month it was ordered in is never charged; the purchase says
  "Lapsed". Money that comes later stays on the account. Paid in time counts,
  also when the run comes after midnight.
- Decided before the questions about charging, so it happens while charging is
  off too; a paid order is made usable then as well.
- **Narrowing:** such orders are no longer charged.

## Use is rated and bought data made usable (unreleased, not tested)

- D-1840: the monthly rating and the run for bought data and credits ended in
  an error (no audience said). They now say the staff's; no right is added.
  While charging is off a month is rated and listed, nothing is asked, and an
  order waits; an approved credit is issued.

## Runs and a switch pressed again (unreleased, not tested)

- Charging by use and bought data save no charge where charging was switched off
  and on again during the run.

## Off means off (unreleased, not tested)

- D-1537: a month or an order asked while charging is switched off is not saved.

## Whether the running month is read whole (unreleased, not tested)

`unfinished.read_this_month` answers ``(whole, sentence)``, and nothing for a
service whose allowance charges no extra use (D-1320).

## Before charging stops, repairs (unreleased, not tested)

- Before charging stops, months, bought data and credits say whether somebody
  can still finish them; credits not yet given are listed (D-1186, D-1187; not
  tested).

## Unreleased

- Says whether the running month of a service is read from its first day
  (`read_this_month`; the use port gives `first_read`) (D-1300; not tested).
- At a take-over the current allowance goes to the new customer.
- The month's use shown and counted leaves out days that were another
  customer's.

## 0.1.0a3 — unreleased

- A credit for use recounted lower is made: billing gets the document numbering (D-771; not tested).
- The settings have a page (not tested).
- A new data price or plan allowance must be usable and unique, and starts today
  at the earliest unless the setting `price.backdated` is on.

## 0.1.0a1 — 2026-08-20

- Extracts Sub's usage-rating decision boundary.
- Produces immutable pre-tax obligations from effective rating rules.
- Creates two directly tenant-scoped, forced-RLS tables.
