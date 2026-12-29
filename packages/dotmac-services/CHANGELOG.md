# Changelog — dotmac-services

## The step waits for the customers' addresses (unreleased, not run)

- D-2576: se_0002 asks the database for `customer_catalog.v1` before it points at a
  customer's address. Corrected in place: never released.

## Steps say `public` (unreleased, not tested)

- D-2444: se_0004 named `tenants` or `parties` without a schema, which
  holds only while `public` comes first. Corrected in place: never released.

## Session reports in groups (unreleased, not tested)

- The link hands usage the kept reports in the order they were kept, without those
  read under a flagged clock.

## Use comes from the counting connection (unreleased, not tested)

- Only the reports of the connection that counts an access server reach usage;
  after a move each session starts from a fresh first counter.

## Looking at services locks none of them (unreleased, not tested)

- A list or a page of services no longer locks the services it shows; a press
  locks its own as before.

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of services failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## A service with a delegated IPv6 range shows its addresses (unreleased, not tested)

- D-1835: reading the addresses of such a service ended in an error. What it
  holds for a move now also names the IPv6 range's own pool and site.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _ended. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.

## Searches by a service's keys (unreleased, not tested)

- The customer searches by address, login and handed-over device are services' own links now (extras of the same names); what is found and who may search is unchanged (not tested).

## Old messages don't count (unreleased, not tested)

- A message handed over before the notice began doesn't count (S2), and the old
  "will be switched off" message no longer goes out on the day it names.

## A customer is told before a stop for an unpaid period (unreleased, not tested)

Answers `money_flows.stop_told`; the "will be switched off" message is not sent
once stops are off or its day has passed. A blocker when it can't be sent.

## Asks customers for service addresses (unreleased, not tested)

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: "Send the stop" and "Check the connection" can be confirmed.

## What must always arrive (unreleased, not tested)

That a service is, or will be, switched off, is back, has ended or changed hands: nobody can choose not to get it
(`may_opt_out=False`, D-1391). An administrator can still switch the whole
message off. A choice made before stops counting.

## Customer care accepts a new service (unreleased, not tested)

With "New services wait for customer care" on (off at the start), a service that
starts waits: Accept, Needs attention, Solved, under `services.service.accept`.
The page says whether the visit and the project's step are done, the subscription
active and the first bill paid; none of it refuses the press. Nothing is held up:
status, charges and messages don't look at it (se_0009).

## A first device (unreleased, not tested)

- A first device given to a service is followed by it (D-1436).
- A device that comes back to a service is named on it again (D-1458; not tested).
## After the money and records reading (unreleased, not tested)

- D-1479: one sold subscription that fails no longer stops the run. "New service" refuses a loaded subscription only until its record is made. The two links beside the charging switch stay here: they name money flows' points as text, so services imports nothing of money flows, and Subscriptions importing Services would have made a circle of modules.

## Services loaded as running (unreleased, not tested)

- A service loaded when the company moved in gets its record by the services
  run, as it stands (on or paused); no notice, login or command. Charging can't
  be switched on while one is missing.

## What must always arrive (unreleased, not tested)

That a service is, or will be, switched off, is back, has ended or changed hands: nobody can choose not to get it
(`may_opt_out=False`, D-1391). An administrator can still switch the whole
message off. A choice made before stops counting.
## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).

## The running month's reading says whether it is whole (unreleased, not tested)

`read_here` answers ``(whole, sentence)`` (D-1320).

## A subscription held before a change request (unreleased, not tested)

`ServicesSide.hold_subscription` (D-1319).

## Unreleased

- The package loads and sets up its tables by itself: it declares the customers'
  tables its keys point into (not tested).
- 'Installation finished' asks a reason, shows first what follows for billing, and is
  refused while a visit or a project's installation step is open (not tested).

- "Who charges it" says, per service, whether this month's use is read here from
  its first day (D-1300; not tested).
- The services side holds a subscription for a change agreed with a fee (D-1295;
  not tested).
- The services side of service changes says whether a service is charged elsewhere (D-1269; not tested).

- At a take-over, "One of theirs" must be in the same area as the service
  (D-813, not tested).

- After a take-over, a former customer's connection that nothing here can end
  stands on "To stop by hand" with why; "Checked, it is off" clears that line
  and nothing else. New column `stop_why` (se_0008) (D-812, not tested).

- A take-over is bound by itself where services and subscriptions are composed
  (`services.hand_over` for other modules' parts). The former customer hears of
  a cancelled visit in the one message that it has ended for them.
- At a take-over the new customer hears that the service will be theirs and
  that a new password must be set, the former one that it has ended for them;
  neither is told it is switched off (D-732).
- A subscription taken over by another customer takes the same service with it
  (`SubscriptionFacts.replaced_by`, `takes_over`, `held_until_active`).
- At a take-over an open outage of the former customer ends.
- A service named after its plan is called by the new plan's name after a
  change (`former_labels`); a name given otherwise is kept (D-625).
- Staff read since when a customer is hit in the company's own time.

## 0.1.0a2 — unreleased

- The speed job (`follow_speeds`) belongs to the network link, so every
  application has it, and the plan's speed is read by the one rule (D-779).
- A hold for non-payment said while services was off is followed when it is on
  again, by a daily run. **Widening:** a service made after the hold, on an
  account that is on hold, is now stopped within a day too (stops off stays off;
  overrides and "kept on" keep working). Not tested.
- The speed job (`follow_speeds`) belongs to the network link, so every
  application has it, and the plan's speed is read by the one rule (D-779).
- A holder of addresses says its customer and its name (not tested).

- Says what of a service may be told to an outside address: name and status.

- Plans listed start when installed, billed after use only, by subscriptions'
  own command (not tested).
- A marked project step that is done installs the service of its sold line; the
  settings have a page (not tested).
- A delegated IPv6 range too; both are in the login's wish. An address given on
  the address pages shows on the service at once (the run stays as the net).
- A fixed address can be given to and taken from a service; an ended service
  gives it back. The app binds the address allocator (`bind_addresses`).
- `module_with_changes` and `module_with_network` answer for services to service
  changes, network assurance and addresses.
- Keeps which services an outage hits (`service_outages`), shows a customer
  their own, and lists them on the outage's page where the app wires
  `outages.ON_OUTAGE`. An app with network assurance beside this must wire it,
  or the start is refused.
- A move changes the address and drops what the service was connected to there.

## 0.1.0a1 — 2026-08-20

- Extracts Sub's service-instance lifecycle boundary.
- Makes transitions append an immutable lifecycle event in the same transaction.
- Creates two directly tenant-scoped, forced-RLS tables.
