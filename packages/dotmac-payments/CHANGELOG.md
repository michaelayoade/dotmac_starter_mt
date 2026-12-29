# Changelog — dotmac-payments

## Step pm_0012 changes its own table (unreleased, not tested)

- D-2440: it named the schema `payments`, which nobody creates, and stopped every
  database there. Corrected in place: it was never released.

## A merchant account can be asked by reading only (unreleased, not tested)

- `account_answer(keep=False)` keeps and holds nothing.

## A payout in a three-decimal currency can be typed (unreleased, not tested)

- The two sums of the payout form take three places; more than the currency has is
  still refused.

## Left-out records are not read as nothing (unreleased, not tested)

- D-1970: Payments is not switched off while a payment number waits, or is paid
  and not booked; the refusal and `removal` name the numbers. **Narrowing.**

## A payment the provider twice didn't know is `not_there` (28 December, not tested)

- D-2159: new state `not_there`, no longer stored as the provider's "failed"; a
  new payment may start, the report closes as `not_there`, asking goes on for
  the usual days from the second time.

## Money a provider gave back is recorded by a person (28 December, not tested)

- One merchant account per provider (D-2061): every further payment connection, and every new key, asks a person whether it is the same account; `provider_accounts` and its answers (pm_0022).
- New: `provider_returns` and `provider_report_answers` (step pm_0021); a report
  keeps the word it is of and the provider's own id; a payout keeps what it paid
  back for refunds that failed. New money check `payments.taken_off_not_back`.
- Changed: a refund's words are matched by provider, merchant account and
  currency; a payment with no connection on record is not guessed. Refund,
  refund-to-check, refund-failed and "dispute ended" reports are no longer just
  closed. A call of a part leaves the list's report of the whole open.
- Fixed: why a payout is not in the books could not be written (pm_0008's rule).

## Left-out records are not read as nothing (unreleased, not tested)

- D-1970: Payments is not switched off while a payment number waits, or is paid
  and not booked; the refusal and `removal` name the numbers. **Narrowing.**


## Unreleased (28 December 2026)

- Removed: the merchant context record definition is gone (left over). Its calls and
  `qualify_provider_cash`, which nothing calls, are unchanged. The table, its rows and its upgrade steps stay.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the payment reference buttons. No check, right or amount changes.

## A refund made on the provider's own page counts (unreleased, not tested)

- D-1932: a refund nobody ordered here was left out, so the payout it is netted
  off was never booked and the monthly comparison stayed wrong by it. One
  function (`given_back.py`) now says what the provider gave back, chargebacks
  and refunds, never more than the payment, never a refund in doubt; the payout,
  the comparison and the provider's list ask it. A later "failed" changes no
  past month. No step, no right. Billing still records nothing by itself.
- The check "a provider kept more than expected" leaves out what was taken off
  for money given back. NARROWING: by what was typed as taken off; more than
  Payments knows of still keeps the payout unbooked.
- D-1943: a payment given back in full is no longer listed as "not paid out".
  NARROWING of that check: a provider that does pay it out and takes it off
  says so in the payout.

## What makes these records (unreleased, not tested)

- The records nothing names a maker of say in words what makes them
  (`made_note=`); none of them claims one the register could not check.
  Declarations only: no right, road or write changes.

## Words about a refund that contradict each other count nothing (unreleased, not tested)

- D-1451: "processed" and "failed" of one refund prove nothing by their order of
  arrival. The money does not count as taken back (`taken_back_in_full`; before,
  "processed" arriving last did). Also where one word names no refund and the
  other is for the same amount of the same payment. New `refund_in_doubt`,
  `end_reports_like`; `take_provider_refund` takes `paired`. Rows kept before
  are read the same way; no step.
- Left: asking the provider which word stands (needs its field names, from test
  mode).



## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the payment reference buttons. No check, right or amount changes.


## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: provider_position. In a
  company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: _money. Only new
  figures; none already agreed, stored or posted changes.

## `confirmations_seen` at the front door (unreleased, not tested)

- Confirmations as named columns, with whether a person set one aside.

## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).

## Money of a month, repairs (unreleased)

- Publishes a provider's position and the payouts' standing for the comparison with the books (not tested).
- `hold_provider_payouts`, `hold_payout`: a payout is locked and read again (D-904; not tested).

## Unreleased

- A refund that fails after "processed", or the other way round, is kept as a second row and the last word counts (D-1426; not tested).
- `held_from`, `taken_back_in_full` and `end_report` for the provider's own list (not tested).
- A refund made on the provider's own page is kept and told, once (D-1415; not tested).
- `confirmed_ids`: the confirmations of one thing's asks (not tested).
- A payout says what was taken off for refunds and why it is not in the books; "Book it" books an older or waiting one (D-607; pm_0017; not tested).
- A reference whose connection is off or whose last question wasn't answered is
  cancelled at once with the reason and who said so (D-729, not tested).
- A provider report keeps the connection it came from and is asked there
  (`pm_0019`, D-658).
- The account or key of a connection isn't exchanged while payments are open on
  it, and "not there" from a changed account ends nothing (`pm_0018`, D-653).
- A payment reference keeps the connection that gave it and the one asked
  about it (`pm_0017`); no other account is asked (D-654).
- A payout says what was taken off for refunds and why it is not in the books; "Book it" books an older or waiting one (D-607; pm_0017; not tested).
- A payment reference says how it ends: it stays (not tested)
- `confirmations_for` (not tested).
- `open_asks_many` and `received_for`: the asks and confirmed amounts of many
  invoices in one read. Approving a slip shows the bank line before the press
  (not tested).
- One ask for chosen invoices keeps which they are (`pm_0016`); none of them is
  asked for again under another target while in doubt or under way
  (not tested).
- Records only its own commands and jobs write are now defined (no pages, forms, files or new rights) (not tested).
- A reference got outside is booked only on a person's word; one number is
  held once (not tested).
- "Recorded by hand" closes a paid reference that can't be booked; month end
  lists one paid on no known day (not tested).
- A reference got outside is kept on what it pays and asked about like any
  other; "It has expired" is a state of its own (`pm_0014`; not tested).

- A reference paid and not booked shows in accounting's "Still open" before a
  month closes (setting `month_unbooked_reference`, default warn; not tested).

- A reference is paid only on the provider's `paid`, for the asked amount and currency, in live money, and is booked on the provider's day.

- Two confirmations of one payment intent take their turn: the intent is locked
  and read again, so it is recorded once. Not run.

## 0.1.0a4 — proposed, unpublished

- Add `instruct_refund` (`InstructRefund`): the refund request id is the
  idempotency key and the provider reference is DERIVED from it
  (`derive_refund_provider_reference`, `rf1-` plus 32 hex), so a retry cannot
  create a second provider-side refund. An amount above the confirmation's cash
  minus every earlier instruction not observed to fail, in-flight ones included,
  is refused (`RefundExceedsConfirmedCash`). Currency must match; replay with a
  changed confirmation, amount or instant conflicts. The module records and
  bounds the instruction; provider I/O stays with the connector and what a
  refund means for a receivable stays with Billing.
- Add `get_refundable_cash_v1`: confirmed, held and still-refundable cash.
- Add `observe_cash_outcome` (`ObserveCashOutcome`) for `REFUND_COMPLETED`,
  `REFUND_FAILED`, `CHARGEBACK`, `BOUNCE` and `ADMIN_CORRECTION`. Identity is
  `(provider_type, outcome_reference)`, or the correction id alone for an admin
  correction. An outcome that names no confirmation of the tenant, or disagrees
  with the confirmation or refund instruction it names, is stored as
  `ATTENTION_REQUIRED` with a reason and is never dropped. Replay is idempotent
  (a parked outcome stays parked); changed evidence conflicts. Exactly one
  terminal refund outcome is applied per instruction.
- Chargebacks, bounces and admin corrections (closed `direction`, required
  `approval_ref`) count against refundable cash, in the module and in the
  database (`cash_reversal_total`). A reversal beyond confirmed cash less prior
  refunds and reversals is parked as `EXCEEDS_CONFIRMED_CASH`.
- A `BEFORE INSERT` trigger guards applied outcomes: the confirmation must
  exist and match, a refund outcome must reference one open instruction of the
  same confirmation, provider, reference and amount (at most one terminal), and
  reversals obey the cumulative bound under the intent-row lock. A forged
  `REFUND_FAILED` can no longer free held cash.
- Add `pm_0007_refund_outcomes`: append-only `refund_instructions` and
  `payment_cash_outcomes`, forced RLS, `SELECT, INSERT` grants only, mutation and
  TRUNCATE refusal, and an insert trigger that repeats the over-refund bound
  under a lock on the owning intent row for writers that bypass the service.
  Downgrade is refused while history exists.
- No fee field and no mandate field: provider fees and autopay mandates are not
  part of this package.
- Published a3 migrations and release history are unchanged. This is a proposal:
  hosted PostgreSQL acceptance, security review, publication and install-back
  verification remain required before adoption.

## 0.1.0a3 — proposed, unpublished

- Extract existing purchase checkout as `PURCHASE_FUNDING`, requiring an exact
  opaque destination before invoices exist; reuse opening, lookup and immutable
  confirmation contracts without granting financial authority.
- Add tenant-only `pm_0004_purchase_funding` to extend the published purpose
  CHECK and protect the full original purchase checkout binding from mutation
  or deletion. Preserve old
  rows, RLS, grants and confirmation immutability; refuse downgrade with funding
  intents. Published a2 migrations and release history remain unchanged.
- Successor identity is proposed source metadata, not release allocation or
  publication approval. Hosted runtime acceptance remains pending.

## 0.1.0a2 — 2026-10-13 (published)

- Enforce confirmed-cash UPDATE/DELETE refusal at the PostgreSQL boundary,
  including deletion cascades, while preserving intent/proof lifecycle writes.
  Bound migration locking and refuse downgrade while confirmation evidence exists.

- Persists exact Money currency scale in additive `pm_0002_money_precision`;
  legacy NULL precision remains unresolved without an inferred default/backfill.
- Exposes frozen tenant-scoped confirmed-cash observations from persisted scalar
  evidence with typed missing/unknown-precision refusals and caller-owned transactions.
- Refuses unsupported scales, nonfinite amounts and Numeric(20, 6) overflow.
- Refuses confirmation replay with a changed amount, currency, source or supplied
  observation instant. An omitted instant replays the original evidence.
- Serializes confirmation, cancellation, expiry and proof submission on the
  tenant-scoped intent row, refreshing stored state after acquiring the lock.
- Reviews proofs in intent-before-proof lock order and leaves review evidence
  untouched when confirmation is refused.
- Adds migrated PostgreSQL races for duplicate/different provider references,
  cancellation, expiry, proof acceptance and competing proof reviews. SQLite
  canaries cover immutable replay and failed-review evidence.
- Preserves the released `pm_0001_payment_intents` migration and existing public
  command fields. This version changes no financial allocation or cash owner.

## 0.1.0a1 — 2026-08-22

- Extracts Sub's top-up intent, transfer-proof and gateway-observation boundary
  (`app/models/billing.py` `topup_intents`/`payments`, `app/models/payment_proof.py`).
- Correlates a settlement fact to an intent addressed by its own reference;
  provider metadata never selects the destination.
- Closes the source's partial-index gap: Sub's active `external_id` uniqueness
  required `provider_id IS NOT NULL`, leaving CRM-origin payments outside it and
  needing a second index to stop a concurrent push double-recording cash. Here
  the uniqueness is unconditional per (tenant, provider type, external
  reference).
- Refuses a confirmation whose currency differs from the intent, and refuses a
  confirmation observed after the intent expired.
- Takes the OPENING and CANCELLATION times from the caller
  (`OpenPaymentIntent.opened_at`, `cancel_payment_intent(cancelled_at=...)`),
  falling back to the wall clock only when they are omitted. `opened_at` is an
  authoritative business fact — when the payer was asked to pay — not a clock
  seam, and a history backfill carries the real one. Expiry is validated
  against the opening time rather than against the moment the caller runs, so
  a migrated intent whose whole timeline is already past is admitted on the
  strength of its ordering.
- Preserves the stored opening time on an idempotent replay, and refuses a
  replay that names a different one: two callers disagreeing about when the
  payer was asked to pay is the same class of defect as disagreeing about the
  amount.
- Creates three directly tenant-scoped, forced-RLS tables.
