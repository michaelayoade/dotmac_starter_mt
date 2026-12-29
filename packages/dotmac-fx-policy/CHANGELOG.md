# Changelog

## The step waits for its last need alone (unreleased, not run)

- D-2607: fx_0003 named needs that another of its needs already implies, and an
  upgrade could break off on it. It still asks the database for all of them, and
  the same steps come before it. Corrected in place: never released.

## After the money reading of the company's day (unreleased, not tested)

- A rate's day is read where it is kept, at world midnight: a rate of exactly
  the greatest age is taken again.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _select, find_rate. In
  a company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## Unreleased

- A rate that can't be read says "Check what was entered.", not the text of a
  program error (D-1355; not tested).
- Upgrade keeps "any" for a company that has fetched rates and never chose
  (`fx_0004`; not tested).
- The books take rates entered by hand or imported until a company chooses
  otherwise (`books_source`, was any) (not tested).

- A rate older than the setting "Greatest age of an exchange rate" (7 days) is
  refused, with the date it has.

## 0.1.0a1

- Add tenant rate types and source registry.
- Add effective observations and effective source-selection policy.
- Add direct-first, explicitly controlled inverse selection with immutable
  determination evidence.
