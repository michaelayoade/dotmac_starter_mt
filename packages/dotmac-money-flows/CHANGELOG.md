# Changelog — dotmac-money-flows

## Settings come with the page they are on (unreleased, not run)

- An application with a payment provider and without the accounts variant did not
  start: importing the package registered eight settings of paying back and four
  of arrangements in the portal that only that variant gives a page. The variant
  now registers them. Without it both are off, as they were at the start.

## The step waits for its last need alone (unreleased, not run)

- D-2607: mf_0018 named needs that another of its needs already implies, and an
  upgrade could break off on it. It still asks the database for all of them, and
  the same steps come before it. Corrected in place: never released.

## Settings move by the kernel's road (unreleased, not tested)

- D-2497: mf_0022 uses the kernel's `carry_settings`. The SQL is the same.
- "Waiting for money" says why a customer sees only their own accounts. The view is
  the same.

## A name too long for an invoice line (unreleased, not tested)

- A charge whose line name is over 255 characters is refused as invalid, before
  anything is saved.

## A step says `public` (unreleased, not tested)

- D-2473: mf_0022 named `domain_settings` without a schema, which holds only while
  `public` comes first. Corrected in place: never released.

## A postpaid customer's charge can be invoiced (unreleased, not tested)

- D-2445: who pays ahead comes from Billing's `collection_timing_of`, never from
  when the customer is invoiced.

## The pay link says whether a payment can be made (unreleased, not tested)

- D-2329: asked by reading only.

## The export and import rights move too (unreleased, not tested)

- D-2336: mf_0022 renames all four rights of the ways to pay.

## Invoicing moves to Billing (29 December, not tested)

- mf_0022 moves two rights and four settings to Billing, each once. The ways to
  pay are not copied (no installation holds any): a row in the old table stops
  the step before it changes anything; they are typed again in Billing.
- The money check `money_flows.withholding_not_noted` is
  `billing.withholding_not_noted`.

## Paying back and returned money (29 December, not tested)

- Every press on a request to pay back locks the billing account first, as a
  bounce does. The "payment bounced" mark is taken off when billing says no
  return of the payment stands.
- `lock_before_the_bank`: the bank's confirmation locks the billing account
  first too (it took Banking's lock before it, a bounce the other way round).

## A pay-back paid out and taken back (unreleased, not tested)

- "Still stands" names what the customer owes, not the whole request, and
  nothing where nothing is owed. Needs the billing that has `IS_OUT`.

## A bounce with a pay-back asked for (unreleased, not tested)

- D-2156: the pay-back is stopped or marked through the guard's `told` writer `pay_back_withdrawn`.

## A payout with money paid back is booked (unreleased, not tested)

- `brought_back` of a payout goes to billing with it (D-1955).

## A bank line is matched again (unreleased, not run)

- D-2240: the receipt's "match" declares its parts and locks those typed.

## A refused payout keeps its reason; a small app says nothing false (unreleased, not tested)

- The reason stays until the entry stands, at a second "Book it" too.
- Without Accounting a booked payout no longer says the books refused it.

## A payout the books refused says so (unreleased, not tested)

- D-2185: the payout keeps its words where no entry stands.

## An invoice with tax is issued (unreleased, not tested)

- D-2183: billing's commands reach the tax register as Tax itself writes it; without
  that the guard refused every taxed invoice, void and credit.

## A booked payout with its bank entry is withdrawn; the bank is the entry's (unreleased, not tested)

- D-2184: the booking and the bank entry are locked together before either runs.
- D-2185: a payout is not booked to another bank account than its entry's.

## Left-out records are not read as nothing (unreleased, not tested)

- D-1970: released without Banking while the database keeps it, a credit paid
  back is not marked sent by hand. **Narrowing.**

## The charge, tax and next-period points say what they do (unreleased, not tested)

- The tax giver gains `determine`: storing the tax of a charge is a call of the
  entry, with `Taxed.prepared` handed back to it. The same work as before.

## A switched-off module is never "nothing to ask" (unreleased, not tested)

- D-2108, D-2107: while the module that owns a charge is switched off, "Stop" on
  its waiting charge and voiding its invoice are refused, naming the module.
  **Narrowing:** both passed before.
- D-2110: a period paid ahead whose money did not stay is told to its owner once
  the owner is back. `PeriodOwner` gains `still_held`.

## Twice "not there" is not "failed" (unreleased, not tested)

- D-2159: the ask reads `not_there`; the ask and the key's mark are read again
  under the ask's lock before it is said.

## The run that stops unpaid services runs at least twice a day (unreleased, not tested)

- D-2028: `service_stop_catch_up` can't be put further apart than 12 hours. At a
  day or more every notice counted as unseen and nobody was ever stopped.
  **Narrowing:** such a schedule is refused.

## Charging and stops only in the test kit's throwaway copy (unreleased, not tested)

- `shut_by_code(db)`: with `PROVEN` False, charging works only where the live
  connection stands in a throwaway database of the test kit and the process
  isn't production. Every installation is shut.
- The same question first in every stop for non-payment: nothing is warned or
  stopped, the mark is kept, "Turn prepaid stops on" is refused. Switching a
  paid service on again and turning stops off work as before.
- A switch counts in production only if pressed since charging was proven, so
  every company presses anew.
- While shut: the stop switch and the stop preview say "Services aren't stopped
  for non-payment yet.", and the work list gives that reason (D-1997). A stop
  already told, a queued charge and a queued warning stop nothing (D-1995);
  `SubscriptionFacts.stops_shut` says so to services, and a queued stop whose
  facts are unknown is left to the services run. Paying still lifts.

## A charge waits for the numbering answer (unreleased, not tested)

- D-1902: a charge whose invoice gets no number yet, after a restore, waits with
  numbering's sentence and is asked again, instead of stopping the run.
- D-1919: App health names a charge held after a restore, without pricing it.

## After a restore: records' and access' points (unreleased, not tested)

- D-1795: without the integrator installed the module loads again. "Bill it" is
  not offered, and its preview not answered, while it is shut; its preview also
  asks the right to read accounts.

## After a restore: points of the review (unreleased, not tested)

- D-1899: "Stop" on a waiting prepaid period of a running service is refused: end the service first (narrowing). `ChargeSource.stop_ends_billing`.

## The closing form sees what still waits (unreleased, not tested)

- D-1795: its part of the final bill lists the account's waiting charges and
  answers `still_waiting`.

## After a restore a charge of the lost hours waits for a person (unreleased, not tested)

- D-1795: for an account that pays after use, a charge of something begun before
  the pause of the last restore is kept waiting instead of invoiced by itself.
  "Stop" ends it. "Bill it" (rights: retry and issue invoices) is shut until the
  owner has decided about second invoices; it also refuses while a payment
  provider's list isn't read to the end since the confirm. Prepaid is not held.
  `ChargeSource.really_began`, `charging.began_at`. Step `mf_0021`; requires `app_restores.v1`.

## Calls the type check could not follow, and presses (unreleased, not tested)

- D-1615's bare price is asked of a source that says it (`DatedChargeSource`); without one the service stays off, as before. No amount, posting or right changes.

## "Processed" after "failed" is to check, not a refund (unreleased, not tested)

- D-1451: such a refund is reported as `refund_to_check`, never as `refund`; the
  list's report of the payment stays open. Without the provider's reference of
  the refund, the same where the other word is for the same amount. Needs the
  payments change of the same entry.

## The account a charge stands on (unreleased, not tested)

- D-1906: `charge_account` says which account a funded or waiting charge stands
  on, for a source that holds it while deciding.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _elsewhere_days,
  _record_sent, _withholding_not_noted, compared, differing_rows, to_pay. In a
  company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## A paid charge is not read in a circle (unreleased, not tested)

- D-1883: a paid charge whose invoice still waits answers "paid" to its own
  source while its period is read, so the run goes on for the account.
- The daily run tells nobody to press on a charge that was asked already and
  waits for money: money pays it by itself.

## The run leaves charges from before the switch's day (unreleased, not tested)

- D-1851: a charge kept waiting that began before the switch's first day is not
  asked by the daily run; it stays listed with the reason. A paid one still gets
  its invoice; a person's "Try again" asks it.
- A charge source may declare `begun` (the moment bought or begun); else the
  period's start, the use's start, the day it is due.
- **Narrowing:** those charges wait for a person, also extra use of the month
  charging was switched on in (the month began before the day).

## It starts without its accounts variant (unreleased, not tested)

- D-1842: the module gives the balances to banking but did not say it works
  with banking, so an application composing it alone stopped at the start.

## Waiting charges are asked for again (unreleased, not tested)

- D-1827: the run for waiting charges, its used days and "Try again" ended in an
  error before asking (no audience said). They now say the staff's; no right is
  added. Nothing changes while charging is off, apart from a person's "Try
  again" on a charge kept while it was on.
- "Try again" is refused where charging would reach real people, as the run is.

## A waiting charge's version may rise alone (unreleased, not tested)

D-1664: step `mf_0020` lets an unpaid waiting charge of a service rise in version
by one with nothing else changed; a stopped service is let go on by two such
rises. Without it the database refused, and the account's payment run failed.

## The account lock once a call (unreleased, not tested)

D-1663: `ask_for_charges` takes the billing account once, not once a charge, and
`say_short` takes it too; it now gets the account.

## A reason whose oldest charge is silent stays on the health line (unreleased, not tested)

D-1662: a charge that can't be read counts as refused; where the oldest is no
longer asked, the next of its reason is looked at, five at most.

## The account before the waiting row (unreleased, not tested)

D-1657: asking a charge and keeping why it can't be asked take the billing
account first, as every other road does.

## A charge nothing can price warns and stops nobody (unreleased, not tested)

D-1615. While something of the company's own is missing (a tax rate, a code),
a prepaid service gets no new notice and no stop, and a stopped one runs again
once its money covers the price without tax; nothing is held or invoiced until
the charge can be priced. Credit is not paid back while what is still to pay is
not known. The health page lists such charges; after `unpriced_urgent_days`
(3) the line warns.
A charge that can't be read at all keeps the ordinary rule, reading the order of
payment locks nothing, and the health line prices one charge per reason, at most
20.

## A stop notice starts over after a restore (unreleased, not tested)

- D-1627: `confirm-restore` marks every notice whose stop was not sent as
  interrupted, so it is given again with its days before any stop.

## A run charges for the switch it began with (unreleased, not tested)

- `still_charging(db, tenant_id, began)` takes what `begun_with` answered when the
  run began: switched off and on again meanwhile, nothing is saved.

## "Without warning" follows the whole lock (unreleased, not tested)

- While charging is shut here for any reason, customers are warned; turning
  stops off still takes the choice back.

## Shut where the parts disagree, and what was said to be a test is shown (unreleased, not tested)

- D-1573: charging and prepaid stops stay shut while the parts of the
  application don't agree whether it is production.
- "Switch on" shows "Said to reach nobody real"; the sentence about the
  application's own mail names `OWN_MAIL_REACHES_NOBODY`.

## The later stop presses work (unreleased, not tested)

- "Turn prepaid stops on" can be confirmed (D-1574).
- "Turn prepaid stops off" is saved also where charging was never set up (D-1572).
- Days of notice before stops apply again: at least 1.

## A stop message that can't go is said (unreleased, not tested)

- "What waits for me" also says why, when a stop message is switched off or has
  no sender (S4).

## No prepaid stop before the customer was told (unreleased, not tested)

- A stop is sent only when a message about it was handed over and the set days
  passed, or nobody could be reached for "Stop although nobody could be reached,
  after days" (14; 0: only a person). New point `money_flows.stop_told`.
- Without a messages module nothing stops; "stops: yes" is refused there.
- "Without warning" (mf_0019, on the switch row, never a setting): "Switch on"
  and "Turn prepaid stops on" answer it; only the ordinary stop at the end of the
  paid time then doesn't wait for a message.
- "Turn prepaid stops on / off" return the switch (they failed every time, D-1559),
  and "on" asks every blocker.
## Charging asks the kernel what reaches real people (unreleased, not tested)

- The application's own mail keeps it shut outside production until said to
  reach nobody.

## Money-flows says it writes settings (unreleased, not tested)

- `tenant_settings.v1` in `requires` and mf_0018 (D-1560, this module).

## After a restore or a copy, charging needs a new press (unreleased, not tested)

- D-1555: `confirm-restore` and `detach-copy` empty the mark of a switch that
  is on; refused where the integrator is not loaded.

## "Withholding not noted" asks billing and tax (unreleased, not tested)

- The same rows, from one question.

## "A charge on a closed account" asks billing (unreleased, not tested)

- The same rows, from one question.

## "Paid and on no account" asks payments and billing (unreleased, not tested)

- The same rows, from one question; no table of theirs is named here.

## Who switches charging on, and the presses about prepaid stops (unreleased, not tested)

- D-1531: `money_flows.charging.switch` is held by nobody; switching off and the
  stops off ask the new `money_flows.charging.stop`.
- "Switch on" asks "Stop prepaid services that aren't paid: yes / no" and shows
  what each means and how many services it reaches. Later changes are two
  presses; the settings page no longer writes the stop switch, and its days of
  notice need the right to switch on. Requires `role_rights.v1`.

## A test installation that reaches real people charges nothing (unreleased, not tested)

- Outside production, while a live payment or production sending connection is
  on: the press is refused, no run charges, the waiting-charge run does nothing
  and no stop or notice goes out. Production is unchanged.

## A switch belongs to the database it was pressed in (unreleased, not tested)

- Switches pressed before a restore count again in `first_charging_from`, or a
  month could be asked twice; the press says so. Outside production the mark
  starts with "test:", and such rows never count in production.

- D-1540 (mf_0018): switching on keeps the database's mark. With another mark, or
  while outside work is paused, nothing is charged and the list says why.

## Test money only where the start said so (unreleased, not tested)

- D-1541: test money counts by `config.in_production()`, not the raw word.

## One calculation before a prepaid stop (unreleased, not tested)

- D-1534: `total_again(db, tenant, charge)` is the charge's own total at today's
  tax; `covers_again` taxes the other periods today.
- `stops_apply`: whether an unpaid prepaid charge stops anything here.

## Off means off, and nothing before the day (unreleased, not tested)

- D-1537: `still_charging` and `SwitchedOff`: a transaction that began a charge by
  itself asks again under a shared lock on the switch.
- D-1536: used days are asked only once the switch's own day has come.

## The day charging first ran from (unreleased, not tested)

- `first_charging_from`: the earliest day of a switch that is on or was switched off.
## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: Approving a pay-back can be confirmed.
## Pay and bank details out of the history (unreleased, not tested)

- **Narrows:** the history keeps only THAT a paid-back credit's bank code and end digits changed, by whom and when.
  Older lines are hidden the same way when read; no migration (D-1482).

## Money of a month, repairs (unreleased)

- A short paid charge and a waiting one no longer both count the same goodwill
  (D-1299; not tested).
- The comparison of a provider's account and the two payout checks ask billing and payments instead of reading their tables (D-1140; not tested).
- Payouts are recorded, booked and taken back one at a time per provider; a standing booking of a withdrawn payout is listed (D-904; not tested).

## Before charging stops, repairs (unreleased, not tested)
- `open_charges`: a source's unfinished charges, without naming them first
  (D-1188; not tested).
## Unreleased

- A provider's other word about a refund opens its own report and ends the earlier one; an old word said again does nothing (D-1426; not tested).
- A provider's own list of transactions can be read (flow `provider_payments`, off until switched on): a line only leads to the question by reference; a payment already recorded is not asked again; money the list says was taken back is reported once (D-1368, D-1393; not tested).
- A payment the new key doesn't know goes on the list of reports for a person
  (D-728, not tested).
- Each provider's account in the books is compared with what the provider says it holds (D-612; not tested).
- Recording a payout books it or says why it waits, taking it back reverses the booking first, and the exceptions page lists payouts not booked (D-607; not tested).
- A charge kept by goodwill alone whose amount rises is said to be short, and waits; goodwill counts beside unused money there (D-1263; not tested).
- The customer is asked without the goodwill on the account, taken off once (D-1264; not tested).
- Each provider's account in the books is compared with what the provider says it holds (D-612; not tested).
- Recording a payout books it or says why it waits, taking it back reverses the booking first, and the exceptions page lists payouts not booked (D-607; not tested).
- A payment the new key doesn't know goes on the list of reports for a person
  (D-728, not tested).
- The list of invoices from before the first terms shows what is still open, not the whole total (D-820; not tested).
- A payment that names invoices and brings the kept-back tax too pays all that is open (D-765; not tested).
- A payment of the sum less the kept-back tax is put on the invoice (D-676; not tested).
- `waiting_in_order` says whether a charge waits behind the services;
  `waits_behind_services` says it of a charge not asked yet (not tested).
- Money held for one charge is free for nothing else; a charge of the run that
  billing or the
  flow refuses (other content included) no longer undoes the account's others (D-599; not tested).
- A paid charge keeps its goodwill too, part and part as well (mf_0017); a waiting charge paid with goodwill is dated no earlier than the goodwill; what is left to pay counts it (D-784, D-782, D-785; not tested).
- "Charges waiting" links the billing account; the reason no longer names the
  customer (mf_0016; C3; not tested).
- A prepaid charge takes goodwill before the customer's own money (mf_0015;
  D-700; not tested).
- Money and goodwill go by themselves only to invoices the account's customer sees (D-825; not tested).
- Matching, undoing and stopping say what undoes them, or why nothing does (not tested).
- "Stop asking" says that asking again is an ordinary new invoice. (not tested)
- `covers_again` takes `held`, per charge (D-756; not tested).
- Bank matching and the invoice link ask billing by public names, no longer its
  tables or private functions (not tested).
- A confirmed, not yet booked payment for a next period counts as coming; a fault
  in setting aside or giving back refuses neither the payment nor the return
  (not tested).
- A point for periods paid ahead: money added for one is held in the save that
  books it; `waiting_in_order` reads what money pays first (not tested).
- `beside` for the portal; the slip showing's words are declared (not tested).
- The showing before approving a slip refuses a line that can't be used and
  says the amount the customer gave (not tested).
- A bank binding answers `words(ctx, line_id)` or the app fails at start.
  Approving a slip against a line shows the line's words first, always
  (not tested).
- The portal partner's `held` takes several invoices; new `started` and
  `received` (not tested).
- A bank line names a customer only by their whole name or number as whole words; otherwise a person says why the line is theirs.
- The partner of `billing.portal_payments` (`own_payments.module_with_portal`),
  behind the setting `customers_pay_in_portal`, off at the start. One payment
  for chosen invoices pays only those, whole, oldest due first (not tested).
- A line is not given to a customer while a provider's payout of the same amount on that account is unmatched (not tested).
- A bank line given to a customer locks every row first, so match and undo can
  run; private lines ask banking's right and their words are not copied; billing's
  "seems to be in already" can be answered (not tested).
- A bank statement line is given to a customer (`bank_money`, `mf_0010`, with
  billing's customer accounts and banking): payments already recorded are
  matched, the rest is unused money; parts add up to the line; undo gives both
  sides back (not tested).
- Records say how they end and actions what undoes them (not tested).
- `charging.accounts_of`, `covers_again` and `credit_unused` (billing's credit
  command for the unused days of a period).

- `charging`: the one place a charge is asked for (`ask_for_charges`,
  `charge_state`, extension point `money_flows.charge_sources`, lock rank 700).

## 0.1.0a5 — source candidate, not yet published (W04 PR-C: withholding triggers verified against Billing)

Source only. a4 is published and tagged `dotmac-money-flows-v0.1.0a4`; this merges after the
Billing a16 change (#1183). No migration, no schema or grant change.
The Billing requirement floor rises to `dotmac-billing >=0.1.0a16` (Billing a16 adds
`get_withholding_discharge_record`).

- `apply_balance_on_withholding_released` re-reads the release with Billing's
  `get_withholding_release`; `apply_balance_on_withholding_accepted` re-reads the discharge with
  `get_withholding_discharge_record`. The published V1 request shapes are unchanged; the caller's
  values are checked, never trusted. Before the account lock a mismatch raises `BalancePassFailed`:
  `withholding_trigger_is_reversal` (an undo or reversal row is the trigger),
  `document_account_mismatch` (published a3 code), `withholding_trigger_mismatch` (document),
  `withholding_instant_mismatch` (`released_at` / `accepted_at` is not Billing's `recorded_at`; a
  naive value never matches).
- Dating floor comes from Billing: `recorded_at` for a release; the later of `recorded_at` and the
  discharge's ledger `occurred_at` for an accepted deduction. A trigger whose original was reversed
  later is not special-cased; Billing's fresh gates decide.
- Architecture allowlist: `get_withholding_release` and `get_withholding_discharge_record` are
  read-only names permitted in `settle.py` only.
- `apply_balance_on_withholding_released` is added to `settle.__all__` (the package export existed).

## 0.1.0a4 — released, tag `dotmac-money-flows-v0.1.0a4` (GAP-4 follow-up: database faults redeliver)

Source only. a3 is published and tagged `dotmac-money-flows-v0.1.0a3`; released
`mf_0001`..`mf_0003` bytes are unchanged. No migration, no Billing requirement
change, and the `dotmac-collections >=0.1.0a3` floor stays (the Collections a4
change is internal to Collections).

- A charge-source read failure that is a `sqlalchemy.exc.DBAPIError` (a database fault) is
  re-raised so the message redelivers, instead of becoming a per-row
  `charge_source_error` step failure. Every other source error stays a per-row step
  failure, including ORM usage errors such as `NoResultFound`. Applies to the four reads: the issue command, the funded and terms re-checks, and retry.

## 0.1.0a3 — released, tag `dotmac-money-flows-v0.1.0a3` (C2b: several deductions on one MANUAL confirmation)

One additive migration. a2 is released and tagged.

- `SettleConfirmationV2` (subclass of V1, so V1 callers are unchanged) carries a tuple
  `deductions` of `SettleWithholdingV1`, for example withholding tax plus agency stamp
  duty, each a different Billing frozen withholding component. Every deduction is
  accepted, in order, through Billing's `accept_withholding_discharge` before the
  whole-invoice pass, so an invoice is discharged by cash plus all accepted deductions
  and the balance still pays whole invoices only, oldest first, skipping misfits.
- The same component (or the same retry key) twice is refused before any owner write
  as `duplicate_deduction_component`. Deductions stay MANUAL-only
  (`withholding_requires_manual_source` otherwise); no source is widened.
- `mf_0003_settle_discharge_list` adds nullable `withholding_discharge_list_ref` (`varchar(160)[]`)
  (every discharge reference, in order). `withholding_discharge_ref` keeps the first
  one; no backfill. `SettleInstanceV1.withholding_discharge_refs` (new field with a
  default) reads the list, or the single legacy reference for an older row.
- Refused before any write: a V2 confirmation setting both `withholding` and
  `deductions` (`withholding_and_deductions_both_set`), and a V2 deduction whose
  document is not the bound document (`deduction_document_not_bound`). A Billing
  refusal of one deduction propagates unchanged with a note naming its position and
  component (no amounts); the caller's transaction rolls every earlier deduction back.
- MED-2: a withholding certificate that arrives after the cash is accepted straight
  by Billing (Payments refuses a zero confirmation), so no settle pass follows it.
  `apply_balance_on_withholding_accepted(WithholdingAcceptedV1)` runs the same full
  pass as `apply_balance_on_invoice_issued` (lock-first order, same gates, whole
  invoices oldest first, misfits skipped), dated at the later of the usual dating
  rule and `accepted_at`, idempotent on the discharge id. Exposed only: wiring it to
  Billing's accepted fact is assembly work (W04).
- Q-F: `apply_balance_on_withholding_released(WithholdingReleasedV1)` runs the same
  full pass after Billing releases an expected-withholding component, dated at the
  later of the usual rule and `released_at` (the release instant), with source
  references `money-flows:settle:release:{release_id}:...`. The assembly calls it from
  delivery of `billing.withholding.released.v1` in a new transaction. Requires
  `dotmac-billing >=0.1.0a14`. No allowlist change.
- Otherwise no Billing change.

## 0.1.0a2 — released, tag `dotmac-money-flows-v0.1.0a2` (GAP-4: the X1 receivables reader)

Published after a1; this added one stateless module on top of it.

- `receivables.BillingReceivablesReader` (X1): implements Collections'
  `ReceivablesReader` over Billing's sealed document exposure (native V1 and imported
  V2) and one caller session. No table, migration, event, lock or clock. It maps the
  exposure to `ReceivableObservationV1` with `subject_ref = "billing-account:{uuid}"`
  and adds `access_hold_from` = `due_at` + the account's `postpaid_grace` read at the
  due date (a terms change that takes effect later cannot move it). A prepaid
  account's open exposure is `PositionUnavailable("not_postpaid")`; an unverified due
  date carries no due or hold instant; an unknown document is `PositionUnknown`; a
  source owner other than Billing is an authority mismatch. Any other Billing refusal
  raises, so the caller's event delivery retries.
- `BillingReceivablesReader.terms_floor_at` (typed input, the flip instant entered at
  ship time): terms are read at the later of the instant and the floor, because Billing
  refuses back-dated terms and an item issued or due before the flip has none. If none
  exist even then the reader returns `PositionUnavailable("account_terms_missing")`
  (no poison message, no queue); any other Billing refusal still raises.
- Depends on `dotmac-collections >=0.1.0a3` (contract classes only; no Collections
  function is imported). Own-commit allowlist widening: `receivables.py` may read
  `get_effective_account_terms`, `ReceivableExposureV1/V2` and `DueDateBasisStatus`.
- Version surfaces move to `0.1.0a2` (pyproject, manifest, package, lock).

## 0.1.0a1 — released, tag `dotmac-money-flows-v0.1.0a1`

Published first; not composed into any assembly by Starter.

- Tenant-plane manifest (`money_flows` / `mflows` / `mod_mflows` / `mf`), the
  instance-table allowlist and the Settle outbox event types.
- Migration `mf_0001` creates `settle_instances` with forced row-level security,
  no DELETE grant for the runtime role and a trigger that holds the whole
  transition graph: insert only as settled, refused or unapplied at version 0;
  refused to refused, settled or unapplied; unapplied to resolved only; settled
  and resolved terminal; every update advances `version` by exactly one; identity
  columns and an accepted `settlement_id` never change. A resolved row keeps its
  settlement and reason code.

- F1 Settle: `settle_confirmation`, `record_settle_refusal`, `retry_settle`,
  `get_settle_instance` and `list_settle_attention`, with the typed contracts, the
  `SettlementTargetResolver` and `SettlePolicyReader` ports and the
  `SettleRefused` error. Everything runs in the caller's transaction; no commit,
  rollback, savepoint, clock or timer. The row is written once at its outcome and
  a replay returns it with no owner call. The target comes only from the payment
  intent. Manual entry and transfer proof are off by policy default.
- Posting instant: Billing's claim and postings use the Payments cash
  observation's `observed_at`; the settle command carries no caller instant.
- No partial payments (C2a): cash always lands as available credit and the
  balance pays whole invoices only, via Billing `apply_available_credit`
  (Settle is its only allowed flows caller). A short bound payment stays as
  balance with the invoice open (`settled`, nothing applied); excess and
  deposits pay other open documents oldest due first, skipping any that does
  not fit. Accepted withholding is posted before the whole-invoice test.
- `list_settle_attention` pages by a `(created_at, id)` keyset cursor.
- Depends on `dotmac-billing >=0.1.0a12` and `dotmac-payments >=0.1.0a4`.
- A database test applies the schema vocabulary rule to the live `mod_mflows`
  catalog.

- GAP-L1: `on_account_credit_changed` pays a prepaid account's pending charges when
  credit arrives without a deposit (opening lot, admitted held partition, reversed
  refund or allocation), routed for every `billing.receivable.position.v2`. Dated
  `max(due_at, newest credit line since due_at)`. New contracts
  `AccountCreditChangedV1` / `CreditRecheckOutcomeV1`, event
  `money_flows.funded_charge.credit_recheck.v1`, and
  `record_funded_charge_attention(continue_credit_recheck=True)`. The account
  statement read moves to the private `_credit_dating` module (read-only allowlist
  entry); Settle is unchanged. No Billing change, no migration.

### Before release

- Measure the oldest-due-first page walk of `list_open_receivable_documents`
  under the account lock on an ST-4-scale account (many open invoices). No such
  fixture exists in the repository yet (the opening scale fixture is a census,
  not an account's open documents), so none was built here.
- Raise the kernel floor to the kernel release that carries the `money_flows`
  migration-namespace reservation. MET: the floor is kernel `0.1.0a110`.

- Migration `mf_0002` creates `funded_charge_instances` (F2 FundedCharge) with
  forced row-level security, no DELETE grant and a guard trigger: insert only as
  pending, discharged or attention_required at version 0; pending to discharged,
  attention_required or withdrawn; attention_required to attention_required,
  pending, discharged or withdrawn; discharged and withdrawn terminal; version
  advances by exactly one; identity columns and recorded discharge references
  never change. There is no deadline, timer or cancellation: `deadline_at` and
  `resolution_ref` exist only as common columns and CHECKs pin them NULL.
  `mf_0001` is unchanged. No flow behaviour yet.
- `charge_ref` is capped at 1024 bytes (a CHECK on `octet_length`, not on
  characters). `charge_ref_for` refuses a longer identity with `ValueError` and
  writes no row, so a charge source must keep its identity short.

### F2 FundedCharge (D2)

- `start_funded_charge`, `on_settlement_settled`, `record_funded_charge_attention`,
  `retry_funded_charge`, `get_funded_charge_instance`,
  `list_pending_funded_charges` and `list_funded_charge_attention`, with the
  typed contracts, the `RatedChargeSource`, `FundedChargePolicyReader` and
  `FundedChargePorts` ports and the `FundedChargeRefused` and
  `FundedChargeStepFailed` errors. Everything runs in the caller's transaction;
  no commit, rollback, savepoint, clock or timer.
- Prepaid is pay as you go. A due charge the balance covers in full is invoiced
  (Billing `issue_rated_invoice`) and paid from available credit
  (`apply_available_credit`) in one transaction: `discharged`. Otherwise it is
  held `pending`: nothing in the ledger, no deadline, no cancel. Whole charges
  only, oldest first, skipping any that does not fit.
- The contract type is read from Billing (`get_effective_account_terms`) at the
  instant the period would start. A postpaid account is refused at start
  (`not_prepaid`, no row); a charge that has become postpaid while pending is
  `withdrawn` (`contract_type_changed`) with nothing posted. A charge the source
  no longer holds is `withdrawn` (`charge_withdrawn`).
- The prepaid period starts when it is paid. The instant is the due date at
  start, `max(due_at, settlement.observed_at)` on re-evaluation and the same
  rule over the recorded funding settlement on retry. The charge source builds
  the `IssueRatedInvoiceV3` for that instant; F2 refuses a command that is not
  the charge's own identity, account and total with a verified period starting at
  the instant (`charge_command_mismatch`, `attention_required`, no owner write).
  The charge identity must not depend on the period dates, and the source (not
  flows) schedules the next charge.
- Access signal (D-F2-7): the service is off exactly while a `pending` row exists
  for it; `attention_required` never counts. F2 emits
  `money_flows.funded_charge.access.v1`, shaped like the Service Access Policy
  `RecordAccessInputV2` (signal PREPAID_DEPLETED), only when the state changes.
  Its `source_version` is the sum of `version + 1` over the service's rows under
  a service advisory lock, so consecutive charges of one service always rise. F2
  must be the only PREPAID_DEPLETED writer.
- `reevaluation_batch_cap` (policy default 20) bounds the pending rows examined
  per transaction. The rest continue through `money_flows.funded_charge.reevaluate.v1`,
  which the assembly routes back to `on_settlement_settled`. The continuation
  carries a keyset cursor after the last row examined, so a row skipped for lack
  of funds is never examined again by the chain and the chain always ends.
- New event types: `funded_charge.discharged.v1`, `.attention.v1`, `.access.v1`
  and `.reevaluate.v1`, all in the manifest.
- Depends on `dotmac-billing >=0.1.0a13` (account terms) and
  `dotmac-service-access-policy >=0.1.0a2` (contract classes only).

- Contract type and identity are decided before funds: a pending or retried row
  whose account is no longer prepaid at the period start is withdrawn whatever
  the deposit, and a charge the port reports under another key or account is
  `attention_required` (`charge_command_mismatch`) with no owner write; the funds
  check always uses the row's own account. A charge-source failure on one row is
  a `FundedChargeStepFailed` for that row (`charge_source_error`).
- `funded_charge_instances` rows are never pruned: the access `source_version`
  is a sum over a service's rows, so deleting or archiving rows would lower it.

- F2 D3: `reevaluate_account_terms` and `AccountTermsChangedV1`, a per-account
  terms re-check. Each pending row of the account is gated at `max(due_at, at)`:
  no longer prepaid is `withdrawn/contract_type_changed` (service resumes), a
  vanished charge is `charge_withdrawn`, a key or account mismatch is attention.
  It never pays or issues, leaves `attention_required` rows alone, is idempotent,
  takes locks in the `on_settlement_settled` order and continues over the batch
  cap with the new `money_flows.funded_charge.terms_recheck.v1` event. No
  migration, no new table; `funded_charge.v1` is unchanged.
- F2 N1: `start_funded_charge` reads the account's contract type after taking the
  account lock, not before, so a terms switch committed while a start waited is
  refused (`not_prepaid`) instead of leaving a pending row after the re-check.
  Lock order unchanged; no migration. A start after the re-check for a charge due
  before the switch still holds pending: the caller re-runs the re-check whenever
  a start returns pending (replays included), with `at` = the latest terms
  version already in effect, never a future one (README). A postpaid start is
  still refused before any lock.

### Release gates (F2)

- Billing `0.1.0a13` must be published before money-flows `0.1.0a1`. MET: it was
  published before a1. The kernel `0.1.0a110` floor is also MET. The L6 deposit
  page-walk measurement and the reseller-scale re-evaluation test (many pending
  rows on one account) are not claimed met here.
- Not covered by a test here: an opening-lot credit funding a charge (Billing
  admits opening lots through a sealed window under a restricted role, which the
  scratch fixture does not provision).

- GAP-3: `apply_balance_on_invoice_issued` runs the C2a pass when Billing issues a
  postpaid invoice (account lock first; gates read after it; prepaid and
  `deposit_application=none` are no-ops). No row, event or attention item; owner
  failures raise and a replay posts nothing. Settle may now read account terms and
  funding availability (allowlist widened from FundedCharge only), and the
  account statement (Settle only). Applications are dated the latest of the two
  invoice dates and the newest cash received since (spent or not); the source
  reference carries the document's Billing `source_version`; faults raise the
  new `BalancePassFailed`. An overflowing statement window is split (newer half
  first) rather than failing.
- GAP-5: F2 takes the invoice period from the Billing account terms. The period is
  built from day or month units counted from its own start in the policy's billing
  time zone, clamped to the month end (private `_service_period`); F2 also requires
  `advance`, `due_at == issue_at` and the policy time zone. `FundedChargePolicyV1`
  gains `proration` (`actual_calendar_days` default, or `none`) and
  `billing_timezone` (default `UTC`); `RatedChargeV1` gains optional
  `period_starts_at`/`period_ends_at` for a prorated charge (full price in `total`,
  amount due by actual calendar days, half-up once). No day left is withdrawn as
  `period_elapsed`. No migration, no Billing change; the flows stdlib allowlist adds
  `zoneinfo`.
- GAP-5 review: every F2 command reads the policy through one check that refuses
  an unknown `proration` value or time zone (`ValueError`, nothing written);
  `retry_funded_charge` without a funding settlement dates the charge at the newest
  credit since `due_at`; the flows architecture rules ban `zoneinfo.reset_tzpath`,
  `clear_cache` and `from_file`.
