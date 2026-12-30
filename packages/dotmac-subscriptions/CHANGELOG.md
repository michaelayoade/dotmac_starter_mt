# Changelog

## Charged elsewhere starts without money flows (unreleased, not run)

- D-2244: the module names `money_flows` among what it works with. Its action
  "Nothing more is billed" is there only with it, and an application without it
  was refused at the start. The package reads the composition that charges only
  when asked for it: importing it without billing failed.

## A period paid ahead hears of a bounce after being switched off (unreleased, not tested)

- D-2110: the period owner says which holds its records still call held
  (`still_held`).

## No warning of a stop while the charging side is shut (unreleased, not tested)

- Where money flows' `shut_by_code` shuts stops for non-payment, no "ends soon"
  and no "payment did not go through" warning is raised or sent.

## A closing statement waits for a period to be billed again (unreleased, not tested)

- D-1937: an older period voided to be billed again, with a newer one already
  billed, is named by the closing statement and by "Nothing more is billed".
  **Narrowing:** the statement is refused until the run has asked it.
- "Nothing more is billed" shows each period to be billed again, with its dates
  and amount, before the press.

## What runs under a sold line names its right (unreleased, not tested)

- D-1007: `_LineWork.running_right`, so that sales shows the words to
  subscription readers only.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the price change buttons. No check, right or amount changes.

## After MONEY's reading of the restore work (unreleased, not tested)

- "Bill this period again" after "Nothing more is billed" is refused: bill it
  by hand (D-1903).

## A closing statement names what was not billed (unreleased, not tested)

- D-1903: the statement is refused while a period, a one-time price or an account
  term is missing and no waiting charge names it (no VAT category, days nobody
  charged, older than a run looks back, credited and not answered, last day
  charged elsewhere not said). A run keeps an ended service open while a period
  of it is too old.
- New action on an ended service, "Nothing more is billed", by the right that
  stops a charge: what is left is shown, a reason asked, and the final bill and
  the run pass the service from then on. Step `su_0018` (three empty columns).
- D-1920: after a month was stopped, an account that now pays ahead is charged
  from that month's end, once.

## After a restore: points of the review (unreleased, not tested)

- D-1899: a period billed after use that a person stopped no longer holds back the periods after it, in the run and in a final bill. A source now says when stopping would end a running prepaid service's billing.

## The final bill's preview says what would wait (unreleased, not tested)

- D-1795: after a restore a line of the preview says that it waits, because it
  may have been billed before.

## A one-time price says when its service began (unreleased, not tested)

- D-1795: the charge source declares `really_began`, asked after a restore
  alone: a one-time price began on the service's first day, a plan difference
  with the change. `begun` and the switch's first day are as before.

## A plan offers the categories charging knows (unreleased, not tested)

- D-1799, repaired: the VAT category box offered tax codes. It offers the categories of `tax.category_code`, each once from its first day, and "No VAT" (`exempt`). Who may not see the categories is told so and can't send the form.

## VAT categories and tax codes are read (unreleased, not tested)

- A plan offers the VAT categories: they are read from `tax.code` (D-1799).

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _each, planned_steps.
  In a company ahead of world time, between midnight and one o'clock: a date
  of today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: __post_init__,
  _setup_charge, change_charge, warn_discount_end. Only new figures; none
  already agreed, stored or posted changes.
- D-1878: "One-time price: give back or keep" keeps who chose, what and why
  (audit subscriptions.subscription.one_time_price). Narrower: nothing; wider:
  nothing.

## The run asks what began after the switch's day (unreleased, not tested)

- The charge source declares `begun`. **Widening:** the run asks a difference for
  a dearer plan taken on or after the switch's first day though its paid period
  began before, and a line loaded at moving in (first switch only) though its
  period did.

## Names of scheduled automations (unreleased, not tested)

- The refusal of a load of running services names a rule only to who may read services or automations.

## Loading running services asks only about scheduled automations (unreleased, not tested)

- A rule started by the record's own events starts nothing for a loaded one (D-1669). A rule on a schedule would reach it, so loading is refused while one is switched on for subscriptions, and names it.

## Paying ahead and the warning before a stop read their settings (unreleased, not tested)

- D-1802: the offer to pay ahead, its price, the warning job and the check
  before a "stopped" message ended in an error. Amounts and rules unchanged.

## Coverage check on a plan (unreleased, not tested)

- A plan says "Company rule" (the default), "Needed" or "Not needed"; step
  `su_0017_coverage_check`. Sales asks it of sold lines.

## A run charges for the switch it began with (unreleased, not tested)

- The charge run, one account charged at once and a paid change of plan save
  nothing where charging was switched off and on again meanwhile. The money
  port gains `begun_with`.

## A warning counts only for the day it named (unreleased, not tested)

- su_0016 also adds `end_told_on`; a paid time that has moved since needs a new
  warning (S1).

## No prepaid stop before the customer was told (unreleased, not tested)

- su_0016 `end_told_key`: the "ends soon" message is kept on the period it named.
- A bounced service no longer follows collections' "stop whom no warning
  reaches"; it follows the new number of days.
- With prepaid stops off no "ends soon" message is made or sent.
- `prepaid.warn_days` is 1 to 90: "without warning" is a choice of the press.
- "Stop though not reached" and its list also take unpaid periods.

## Customer accounts are asked of customers (unreleased, not tested)

- Same rows as before; no table of customers is read here any more.

## Writes by field name name their record (unreleased, not tested)

Loops of `setattr` become the kernel's `write_fields`, which names the record and
never writes its status. Nothing else changes.

## Data that holds no money says so (unreleased, not tested)

- D-1717.

## The warning days and the prepaid stops (unreleased, not tested)

- `prepaid.warn_days` 0 is refused while unpaid prepaid services are stopped.
- The blocker about the stop message asks only where services are stopped.
- A waiting "the prepaid service will stop" message is not sent once stops are
  off (D-1530).

## A planned price is checked again (unreleased, not tested)

- D-1538: an agreed or protected price is not moved by a change planned earlier.

## The warning before a prepaid stop (unreleased, not tested)

- D-1534: the warning asks the calculation the charge uses, at today's VAT.
- D-1535 (part): `prepaid.warn_days` starts at 3; with stops off a bounced line
  is not held for a message.

## Off means off, and nothing before the day (unreleased, not tested)

- D-1536: the charge runs, "Buy next period" and an add-on never charged take a
  switch as on only from its own day.
- D-1537: switched off meanwhile, a run stops and saves nothing more.

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: "Bill on", "Take over" and a hand-over that already stands can be confirmed.

## What must always arrive (unreleased, not tested)

That the price of a service goes up: nobody can choose not to get it
(`may_opt_out=False`, D-1391). An administrator can still switch the whole
message off. A choice made before stops counting.

The same for "Discount ends soon" (the price goes up after it) and "Your service is
to end" (not tested).
## Loaded services are said to Services (unreleased, not tested)

- `running_already` on `services.subscriptions`: those loaded as running whose
  plan gives a service.

## What must always arrive (unreleased, not tested)

That the price of a service goes up: nobody can choose not to get it
(`may_opt_out=False`, D-1391). An administrator can still switch the whole
message off. A choice made before stops counting.

The same for "Discount ends soon" (the price goes up after it) and "Your service is
to end" (not tested).
## Moving in: repairs after the money reading (unreleased, not tested)

- Days before the switch day are asked only under the first switch; a file is
  refused once charging was ever on.
- A paused service is not asked for the days it stood still.
- Billed after use, periods count from the first day not billed: the invoice day stays.
- The same reference with another plan, VAT category, "includes VAT" or on/paused is refused.
- Refused while an automation on subscriptions is on.
- The old number is always in the description.
- A known number with another customer or billing is refused.
- One old number on more than one row is refused (D-1418).

## Running services loaded at moving in (unreleased, not tested)

- Import "Running services (moving in)": where handing over is switched on and
  charging never was. Each row becomes a running subscription, billed and paid up
  to the days said; no message, charge, order, service record or equipment
  command. New right `subscriptions.opening.load`, asked with activate, plan price
  and write. New column `carried_in` (su_0015): from the said day on nothing is
  left out, also before the day charging is switched on.

## A handover over a month not read says so (unreleased, not tested)

Taking the charging over a running month whose extra use was not read here from
its first day needs "nobody charges it", on the page and per line of a file
(D-1320). `use_of_service.read_here` answers ``(whole, sentence)``.

## Before charging stops, repairs (unreleased, not tested)

- The points other modules tell a service's use and their unasked use through say how they are asked and who sees what they give (not tested).
- The last handover takes one turn for the organisation and waits only for what
  somebody can still finish; the health page says what is counted and no longer
  reads every old charge (D-1185 to D-1188; not tested).

## Unreleased

- Says to sales which plans staff may put on a quote, and a plan's price for a
  customer and place (not tested).

- "Who charges it" shows, where this application takes the charging, what of the running month was read here (D-1300; not tested).
- Every module with something of a service's use or charges is asked before a handover (D-1269; not tested).

- "Bill this period again" is refused for a service handed to another system, which no run here bills (D-1143; not tested).
- Before charging stops: the version that charges lists ended services' charges that wait, what only it can finish and use not yet asked, and the last running service isn't handed to another system while any stands (D-1078; not tested).
- Money set aside for the coming period counts as there: no warning of a stop
  for it (D-756; not tested).
- Paying ahead: a record that no longer fits is given back before the charge is
  asked; no money of another customer's account is set aside (not tested).
- The "renewed" message names what renewed now, and is said once (Q4; not tested).
- The portal offers no extra that gives no more speed than the plan (D-814).
  In a plan change's words the extras that will give nothing come last, two at
  most (D-815; not tested).
- An extra that is not faster than the plan is said so where it is added, and a
  plan change names the extras that will give nothing (D-778).
- The take-over asks which installation address the new customer gets: a new
  one, or one of theirs. What goes with it is declared by modules
  (`subscriptions.take_over`); `bind_take_over` is gone.
- "Activate" on a subscription taken over from another customer asks for the
  new customer's billing account first, where billing is composed (D-732).
- `speeds_of` says the speed a service should have: the plan and every paid
  extra, each figure the fastest of them; an extra never slows the plan.
  `gives_service.speeds`, a second reading, is removed (D-619).
- A new speed begins with the day its terms begin, not when they are written
  (D-620).
- An extra stays on where nothing is owed for it: a customer who pays after
  use keeps it whatever became of its last bill, and a full credit by a person
  does not take it off (D-668).
- Taking over by another customer keeps the service: login, addresses and
  device stay, nothing is drafted to fetch a device. A service that ran is held
  until the new subscription is active, or runs for
  `take_over.days_before_active` days (0). The setting stays off (D-616).
- The take-over says first what goes with it (`bind_take_over`): the former
  customer's changes and visits are called off, a begun visit refuses it, and
  the new customer gets an installation address of their own.
- Bounce: "needs money" counts from the stop day of the bounced period; the portal
  line reads a past renewal day as waiting (D-595, D-597; not tested).
- Money paid ahead still held after its day is on the list of what waits for a
  person (not tested).
- Paying ahead: money that couldn't be set aside is said to the customer; VAT up
  leaves the money held until the difference is there (not tested).
- Paying ahead asks only what is not on the account already, and a change of terms,
  plan, account or planned end gives back at once (task `check_next_period`;
  not tested).
- Pay for the next period (`prepaid.buy_ahead`, off): a prepaid customer or staff
  set money aside for one period at the price shown, and can take it back. Adds
  `su_0011_buy_ahead` (not tested).
- Before a prepaid switch goes on (P1 to P8, not tested): a period held back after
  a bounce is in the amount; a day that is here reads "waiting for money"; an extra
  alone warns of no stop; every service in the amount is named; the after-message
  is told once; a message whose amount or services changed is withdrawn at sending
  and said anew by the next run; a reading of the charge run writes nothing.
- Prepaid messages and the portal line say one amount for the account: what brings
  back what stopped and keeps what falls due, read from the charge run itself, with
  each service and its day (not tested).
- Prepaid figures: a renewal's cost takes the discount, an announced price and the
  day's VAT; an add-on with its own day no longer speaks for the service; money is
  not counted for a charge nobody can cover; one message per account and day; the
  after-day messages start from the day they are switched on (not tested).
- The warning before a prepaid service stops says what is needed by which day.
  After the day, customers can be told it renewed or what it needs to go on
  (`prepaid.after_days`, 0 = off) (not tested).
- The charge run has the rights of the commands it calls: with money already on
  the account a renewal was refused (D-552; not tested).
- Setting or changing a price also asks `subscriptions.plan.price`. Currency,
  VAT category and billing account are picked; the company's time zone is used.
  Take-over is not shown while its setting is off.
- A plan says whether unused days come back; `credit_unused_days` credits them.
- `module_with_notices` warns before a prepaid service's paid time ends
  (`prepaid.warn_days`, 0); the app binds `bind_customer_people`.
- Plan, plan version, price and subscription are definitions with list and
  record pages; a subscription's status changes by its actions only.
- The contract is the service record: customer, billing account, service
  number, status, causes and dates. Contract lines carry the price source, VAT
  category and whether the price holds VAT (`su_0007_subscription_record`).
- **Breaking:** requires `money_flows`. Charges are asked of
  `dotmac_money_flows.charging`; the scheduled job `charge_run` does it, one
  save per account.
- Settings: invoice a waiting service (yes), take-over by another customer (no),
  time zone of billing dates (UTC). The one-time price setting had no reader and
  is gone.
- Pages: New plan, Put on sale, Stop selling, New subscription, agree another
  price, set billing account, take over. Jobs end pauses that are over and fixed
  contracts. Arrears are billed up to the end of an ended service. A column says
  why a service was not charged.
- The app is not ready until `bind_contract_ports` was called.

## 0.1.0a4

- **Breaking:** require a `catalog_price` contract line to name `(offer_version, price_key)` and
  equal that published `OfferVersionPrice` (charge model, amount, currency,
  scale). `ContractLineInput` gains an optional `price_key`: required for a
  catalog-priced offer version, refused for a contract-priced one. `price_key` is required with no
  deprecation period: a caller that built catalog-priced lines without a key
  now fails. `price_key` is now part of the contract-version replay
  fingerprint. `record_contract_version` refuses a mismatch with
  `contracts.catalog_price_key_required`, `contracts.catalog_price_not_found`,
  `contracts.catalog_price_mismatch` or `contracts.price_key_not_allowed`.
- `su_0004_catalog_price_line` repeats the rule in PostgreSQL on both planes: a
  nullable `price_key` column, a composite foreign key to the price it names
  (MATCH SIMPLE, so a contract-priced line is skipped) and an INSERT trigger for
  the cross-table equality. Contract lines were already immutable. Existing
  lines all have a NULL key, so the foreign key validates immediately; the
  upgrade logs, and never repairs or backfills, the catalog-priced lines that
  pre-date the rule (grandfathered; see
  `docs/inventories/subscriptions-catalog-price-exceptions.md`).
- `su_0005_line_coverage_overlap` refuses, on both planes, an occurrence whose
  rating coverage `[rating_coverage_start, rating_coverage_end)` overlaps another
  non-cancelled occurrence of the same (tenant, contract, contract line key), so
  one contract line is never charged twice for an instant, including the same
  coverage recorded under a new contract version. It is a BEFORE INSERT OR UPDATE
  trigger on the su_0001 pattern (advisory lock, then `exclusion_violation`): no
  extension, nothing in `public`, not deferrable, and it refuses to run under
  REPEATABLE READ. A correction may overlap its own correction chain (Billing
  reads a correction as a replacement) and a superseded occurrence stops
  blocking; a correction must replace an occurrence of the same contract line,
  and a new unique `(tenant, corrects_occurrence_id)` gives an occurrence at most
  one successor. A trigger cannot be `NOT VALID`, so existing overlapping current
  occurrences or duplicate corrections make the upgrade refuse before any DDL.
- Add the `pending_validity` occurrence state (`su_0006_pending_validity`) for
  capped or prepaid renewals. `GenerateRecurringChargeCommand.validity_hold`
  (`capped` | `prepaid`) stores the occurrence at `pending_validity`: it blocks
  its coverage but stages no rated output, and `OccurrenceResult.staged_output`
  is `None`. Only `resolve_occurrence_validity` leaves the hold, from the OWNER's
  evidence (owner code, evidence reference, resolved-at, command id: typed
  columns, NULL until resolution, no JSON). `confirmed` moves it to `emitted` and
  stages the output then; `rejected` cancels it and frees its coverage. The only
  permitted transition is `pending_validity -> emitted | cancelled`;
  `emitted -> cancelled` stays forbidden. `freeze_occurrence_content` is replaced
  (every other column must stay equal; the acknowledgement rule is kept) and the
  downgrade restores the su_0001 body verbatim. `occurrences_for_contract` now
  lists emitted occurrences only, and a non-cash grant requires an emitted
  occurrence. Subscriptions holds no cap, balance or tax logic.
  `resolve_occurrence_validity` now takes `owner_evidence: OwnerEvidencePort`
  (verified inside the locked operation) and `registry`, which binds each hold
  to its owner (`SubscriptionVocabularyRegistry.validity_hold_owners`: prepaid ->
  `billing` when billing is installed; `capped` is unregistered and fails closed
  until an owner is named), stamps the resolution instant from the database
  clock (`resolved_at` is no longer an input), requires `actor_ref` (recorded as
  `validity_actor_ref`), and the database requires `emitted_at = resolved_at` on
  confirmation and a resolution instant not later than the database clock.
- `su_0003` and earlier keep their released bytes.

## 0.1.0a3

- Port `dotmac_sub`'s complimentary and sponsored billing treatment as a
  product-neutral owner on both declared planes (ADR-0006 product-first;
  sources and split recorded in
  `docs/inventories/subscription-billing-treatments-extraction.md`).
- Add `subscription_billing_arrangements` and `subscription_billing_grants`,
  and their `platform_*` counterparts, in the additive `su_0003` revision.
  `su_0001` and `su_0002` shipped in 0.1.0a2 and keep their released bytes.
- Record the seven ported reasons — `internal_service`, `staff_benefit`,
  `partner_service`, `community_support`, `commercial_concession`,
  `sponsored_service`, `other_approved` — as an OPEN declared registry owned by
  this module (ADR-0008). The backing column is a plain string with no CHECK, so
  a product declaring an eighth reason needs neither a module release nor a
  migration. Sub's three PostgreSQL ENUM types are deliberately not ported.
- Make the lifecycle structural rather than procedural: a mandatory end date is
  `NOT NULL`; the approved recurring ceiling is `> 0`; sponsored treatment
  requires a sponsor or cost-centre reference; approval terms are frozen by
  trigger with `active -> revoked` as the only permitted update; overlapping
  open arrangements on one contract line are refused under an advisory lock;
  grants are append-only; and a NEW contract version for a contract with an open
  arrangement is refused — the product-neutral port of Sub's
  `protect_subscription_billing_treatment_terms`.
- Keep the contract line's real, strictly positive price and apply the waiver as
  a bounded non-cash grant. One CHECK relates the contracted amount, the approved
  ceiling and the foregone amount, so a zero-price concealment, a zero grant, and
  a grant above either bound are all unrepresentable. The grant tables carry no
  customer-money column at all.
- Publish `NonCashGrantOutputV1` with the exact foregone-revenue evidence and
  stop there. Sub's entitlement repair, billing-anchor advance, invoice
  suppression and sponsor/expense posting stay with their owners.
- Add `preview_billing_arrangement`, `approve_billing_arrangement`,
  `revoke_billing_arrangement`, `resolve_billing_arrangement` (`standard`,
  `effective`, `protected_drift`) and `record_non_cash_grant`. The product
  supplies the approval horizon as an `ApprovalPolicySnapshot`; the module
  records and enforces the snapshot and never reads a product setting.

## 0.1.0a2

- Flush the contract version before adding its lines, so recording a contract
  version no longer depends on the host assembly's `autoflush` setting. With
  `autoflush=False` the line insert reached PostgreSQL before the version it
  references and failed on `fk_contract_lines_version`; the module now orders
  its own writes, as `dotmac-billing` already does for its obligation.
- Add the bounded `list_effective_offers` owner read for recurring-offer
  discovery. It returns one deterministic effective version per stable offer,
  immutable exact price snapshots, source provenance, total count and explicit
  pagination for tenant or platform scope.
- Keep product/service grouping, availability, eligibility, formatting and UI
  actions outside the recurring-commercial owner.
- Add explicit `catalog_price` versus `contract_price` offer-version policy.
  Contract-priced offers may omit a fake reference price under any declared
  product charge model, including Sub's `dedicated_negotiated` model.
- Require every stored reference price and every contract-line unit price to be
  strictly positive; complimentary/sponsored treatment is a separate non-cash
  grant against that positive price.
- Rebase the package-only source and six proof suites onto current kernel main;
  discard the unrelated salvage-branch payload and raise the kernel floor to
  a94 for open charge-model/source declarations.

## 0.1.0a1

- Extract Sub's cadence, contract-version, proration, rating-provenance, and
  recurring-occurrence behavior behind product-neutral typed contracts.
- Add structurally immutable offer/price publication with exact money.
- Add selectable tenant and platform persistence planes with one lifecycle.
- Correct clamped month-end rate-unit counting so 31 January to 28 February
  rates as one calendar month, with an explicit product-source regression test.
- Publish `RatedObligationOutputV1` and
  `CommercialEntitlementProjectionV1` without importing their consumers.
- Require `dotmac-kernel>=0.1.0a94`, the first released kernel contract carrying
  the manifest-owned `charge_models` and `obligation_sources` declarations
  consumed by the write-path vocabulary guard.
