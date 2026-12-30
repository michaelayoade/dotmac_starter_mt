# dotmac-campaigns changelog

## What nobody hears is not offered or shown as nought (unreleased, not tested)

- D-1933: nothing takes in a reply, an opening or a click yet
  (`contracts.TAKEN_IN`). Until a reply is taken in, the measure "Answers to
  mailings", its data and the choice "didn't answer" are not offered, and a
  marketing campaign's "Answered" reads "Not known". Until an opening is taken
  in, "didn't read" is not offered either, and with neither there is no button
  to choose who didn't. `CounterView.opened`,
  `clicked` and `replied` are `None` where nothing takes them in. Narrowing:
  a saved report or target on that measure finds it gone. Nothing is deleted.

## What makes these records (unreleased, not tested)

- The records nothing names a maker of say in words what makes them
  (`made_note=`); none of them claims one the register could not check.
  Declarations only: no right, road or write changes.

## Calls the type check could not follow, and presses (unreleased, not tested)

- A refusal to schedule, pause or fail a campaign says its status also where the status was set in the same save (it ended in an error). Widening and narrowing: none.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: a marketing task's due day ends at 16:00 company time (was world
  time); new tasks only.

## Customer accounts are asked of customers (unreleased, not tested)

- Same rows as before; no table of customers is read here any more.

## Customers as a campaign's people (unreleased, not tested)

- The link `campaigns_customers` (extra of the same name) takes over what
  dotmac-customers did with campaigns' inner files. Rights and words unchanged.

## The preview says who is left out (unreleased, not tested)

- Before anybody is chosen, a mailing counts who gets none and why: no yes for
  its channel, stopped, no address. Who is on the stop list leaves "would get it".

## Service mailings and offers-only addresses (unreleased, not tested)

- A service mailing no longer goes to an address opened only for offers (D-1597).

## Later reports of a sent message (unreleased, not tested)

- A bounce or delivery said after the step was done is recorded, for the days
  of the setting `report_days` (14). Nothing is planned by it.

## A refusal is said, not "something failed" (unreleased, not tested)

D-1356: sentences for a person are a `Refused...`, a kernel refusal too; the
module's other bare errors are faults and start "fault: ".

## 0.1.0a2 — release candidate

- A marketing WhatsApp message carries the stop link, on the same line; a mailing
  whose text would not carry it is refused or held. "STOP" written back stops
  marketing to that number (D-1562; not tested).
- A repeat, and "Back to plan", ask the later-message rules again; a reply is
  measured at the writer's last message; days after the one before are 1 to
  365 (not tested).
- "Add a later message" on a draft marketing mailing (e-mail and SMS), each
  with its own stop link; at most `series_messages` (3). One cleared address
  no longer stops the company's other mailings (D-1563). Not tested.
- A lead made from a WhatsApp conversation is counted for the campaign of the
  last mailing the writer got, within `reply_counts_days` (30; not tested).
- The sign-up link can't be saved to last longer than a sign-up is kept
  (D-1212, not tested).
- A news sign-up is kept the set days from its message, not from typing, and
  the message says "we send you no offers" (D-1180, not tested).
- Typed dated occurrences for one-time greetings with an explicit IANA zone.
- Optional revision-owned delivery deadlines, distinct from retention.
- Deadline checks before intent publication and immediately before transport;
  expiry cannot overwrite earlier terminal delivery observations.
- Nullable ca_0002 expansion preserves existing unbounded campaigns.
- ca_0002 also repairs the shared snapshot trigger's table-specific field
  access while preserving frozen snapshots and recipient privacy scrubbing.

- Typed recipient stops for replies and quote requests, enforced at timer
  acceptance and at final delivery admission, with terminal history retained.
- The ca_0003 expansion persists tenant-scoped recipient stop evidence.

Publication requires protected-main release CI. Product adoption and Selfcare
activation are separate.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `ae5369c0` by release run
`32484270372`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

Initial tenant-only extraction from Dotmac Sub, with CRM tracking/correlation
parity and explicit retirement evidence.

- Immutable campaign revisions, steps, audiences and recipient snapshots.
- One-time/nurture progression through a typed Durable Timers seam.
- Kernel-consent receipts at audience, delayed-step and final-delivery gates.
- Kernel-outbox delivery intents with missing-publication reconciliation.
- Deduplicated delivery/open/click/reply observations and monotonic projections.
- Explicit PII/evidence retention, privacy scrubbing and rebuildable counters.
- Typed renderer, sender and timer ports plus fakes/conformance checks.
