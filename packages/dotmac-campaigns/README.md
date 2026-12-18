# dotmac-campaigns

`dotmac-campaigns` owns provider-neutral outbound campaign progression for one
tenant: immutable revisions, audience/recipient snapshots, ordered one-time and
nurture steps, consent receipts, delivery intents, normalized observations,
unsubscribe/response evidence, rebuildable counters and repair.

It does not discover an audience. A product submits typed candidate facts and
keeps Party, customer, financial and cohort policy. It does not render a
template, select provider credentials, run a scheduler, deliver a message,
create a conversation or create a Lead. Assemblies bind Template Studio,
Durable Timers and provider-neutral sender ports; kernel consent,
idempotency and outbox remain the corresponding universal owners.

The complete source and retirement evidence is in
[`EXTRACTION.toml`](EXTRACTION.toml) and
[`docs/inventories/campaigns-sources.md`](../../docs/inventories/campaigns-sources.md).
ADR-0056 owns the boundary and the Sub-first/Backoffice-second sequence.

## Public shape

The top-level package exports commands, value contracts, lifecycle services,
read models, the manifest and lineage discovery. Product adapters should type
against the protocols in `dotmac_campaigns.contracts`; shipped fakes and
conformance checks live in `dotmac_campaigns.fakes`.

All mutators receive a caller-owned SQLAlchemy `Session`, mutate/flush and never
commit or roll back. The package is tenant-only in V1 and the independent `ca`
lineage creates every table in `mod_campaigns` with forced RLS.

## Dated greetings

Published `0.1.0a2` carries this capability and stays immutable; the a3
corrections below are unpublished source under `0.1.0a2+dev`.
`DatedCampaignOccurrence(local_date=..., local_time=..., timezone=...)`
represents one explicitly chosen local day. Its `as_campaign(...)` method
returns the existing typed `CreateCampaign` for one immediate step at that
local time, with delivery expiring at the next local midnight. The caller
supplies the channel, template, sender and retention deadlines. Invalid zones,
offset-bearing wall clocks and ambiguous/nonexistent local times are refused.
The shared module supplies no country default, public-holiday lookup or annual
recurrence.

`CreateCampaign` and `ReviseCampaign` also accept an optional
`delivery_expires_at`. NULL retains existing behavior and legacy idempotency
fingerprints. A bounded deadline must follow the scheduled time and fit PII
retention; it belongs to the immutable revision, not the evidence-retention
clock. Apply `ca_0002_delivery_deadline` before using this source version.
Existing rows remain NULL. The expansion is forward-only: dropping the column
would remove a previously admitted delivery restriction.

The existing lifecycle and ports remain the execution path. Late current due
work is receipted without rendering or publishing; work whose next send window
is beyond the deadline is also refused. Assemblies must call
`authorize_delivery` immediately before provider I/O, including retries, so
publication before midnight does not permit transport after midnight.
The gate checks transport admission; it cannot recall a message already
accepted by a provider.
Expiry records the campaigns policy owner and does not unsubscribe a customer,
shorten evidence retention or overwrite an earlier terminal delivery outcome.

Products still own customer selection/eligibility, authenticated staff audit,
preview and confirmation UI, transport configuration and delivery workers.
Drafts remain revisable. Confirmed snapshots keep the existing immutability
contract; changing a confirmed future greeting requires cancellation and an
explicitly reviewed replacement in the product workflow.
`campaign_snapshot` includes the schedule zone and deadline for their UI.
This package change does not install a Selfcare page, activate campaigns in
the reference app, or switch a product's current writer. The dated port
inventory and adoption gates are in
[`dated-holiday-campaigns.md`](../../docs/inventories/dated-holiday-campaigns.md).

## Recipient stop

An assembly interprets a correlated reply or quote request through its product
policy and calls `stop_recipient` with a typed command. The first recorded stop
is durable for that enrollment. It preserves delivery history and applies at
due-work acceptance and final transport admission. This changes neither global
marketing consent nor the Sales pipeline. A message already admitted to
transport cannot be recalled. Recipient stopping requires the
`ca_0003_recipient_stop` migration published in a2.

## a3 corrections (unpublished source under `0.1.0a2+dev`)

These fix defects found reading a2. They are fix-forward only: a2 cannot parse
`delivery_held` or `complaint`, so an a2 build must never run against data a3
has written.

**Progression.** An `accepted` receipt settles a step when there is no
successor, when the successor permits `accepted`, or when the recipient is
stopped; otherwise it waits for a later receipt. Later receipts still update
`delivery_state` by precedence and never reopen a completed campaign. The
default `advance_on` of a step after the first is now `{accepted, delivered}`;
the first step keeps `{delivered}`, so one-time campaigns keep their stored
fingerprint. A nurture create that used the old default and is replayed across
the upgrade conflicts on fingerprint and fails closed. A step that explicitly
requires only `delivered`, or only a failure state, waits indefinitely on a
transport that stops at `accepted`; the operator exit is to cancel. A refusal
(stop, expiry, closed window, consent, scrubbed address, gate) now writes the
rest of the recipient's chain as skipped, so the campaign can complete. If a
settled predecessor no longer permits a scheduled step (for example it
bounced), due work records `predecessor_not_permitted`. `repair_progression`
is bounded and idempotent. It settles an accepted step only where the stored
rules say an accepted receipt settles it (a last step, a successor whose
`advance_on` includes `accepted`, or a stopped recipient), choosing those rows in
SQL before the limit, and it writes successors missing after a settled step.
It never rewrites a stored `advance_on`: a2's default for a follow-up was
`{delivered}` alone, so an a2 follow-up that is accepted and waiting still needs
a delivered receipt or a cancel. Repair does not turn it into an accepted-settled
step.

`DueWorkResult.status` gains three values: `recipient_pii_scrubbed` (the
recipient's address was already purged), `predecessor_not_permitted` (the
predecessor settled in a state this step does not permit) and `already_settled`
(the step was settled before this trigger was delivered). A late `suppressed` or
`cancelled` observation on a step already settled as accepted or delivered is
recorded as evidence but never rewrites that step.

**Delivery gate.** `authorize_delivery` returns one of three decisions.
`allowed` carries the exact message in `message` (address, sender, subject,
text and optional HTML; every field is hidden from `repr`), `refused` carries a
reason, and `held` means the campaign is paused. A held step is published again,
with the same dispatch id, when the campaign resumes; cancelling settles it. A
gate call never rewrites a step that is already settled or accepted by
transport. A scrubbed recipient is refused, never allowed. Accepted limit: if the
gate allowed a message and is called again before any receipt, an unsubscribe in
between settles the step as `suppressed` and a later `delivered` is ignored; the
allowed receipt remains as evidence.

**Marketing category registration.** The assembly must call
`register_marketing_categories("campaign")` at start-up. The kernel honours a
marketing-scoped unsubscribe only for a registered category, so without it every
consent check would answer "allowed" for someone who unsubscribed through this
module. The module therefore raises `CampaignError` (fails closed) on any path
that would consult consent while `campaign` is not registered as marketing.

**Consumer contract.** Commit the gate result, then acknowledge the event for
all three decisions. Create the kernel dispatch with the dispatch id as its
idempotency key, because the outbox is at-least-once. Never cache `message`.
A consumer that reads only `allowed` is still safe: a held step is republished.

**Event v2 and privacy.** `campaigns.delivery_intent.v2` carries only
`{"dispatch_id": ...}`; tenant and correlation stay in the outbox envelope. v1
carried the address and content and is no longer emitted. This module does not
scrub v1 rows because the outbox is kernel-owned. Precondition for adopters:
zero rows of type `campaigns.delivery_intent.v1`; if any exist, stop and raise
a kernel retention decision. `repair_missing_publications` republishes v2 for
unresolved intents whose event is missing or still v1. The manifest now
declares `campaigns.recipient_step_due.v1` in `outbox_event_types`; the delivery
and response codes belong to whichever composition consumes them.

**HTML and complaint.** `RenderedMessage.html` is an optional part beside the
required text; it is refused on a non-email campaign before the intent is
written. `ca_0004_delivery_html` adds the nullable `rendered_html` column so
the gate returns exactly what was rendered; the privacy purge clears it.
`DeliveryState.complaint` settles a step, counts as delivered, stops later
steps, and may not appear in `advance_on`. Address-level suppression stays with
the kernel.

**Counters and reads.** Hot paths apply constant-cost deltas under the campaign
lock; `rebuild_counters` stays as repair. `campaign_snapshot` has a constant
query count and never writes. For large campaigns use `list_campaigns`,
`campaign_overview` and `list_campaign_recipients` (keyset on `(created_at, id)`,
limit 1 to 200) and `recipient_timeline`.

**Lock order.** Campaign, recipient step, intent, counter, timer, then
idempotency and outbox rows. The privacy purge takes no campaign lock and locks
recipients then intents `FOR NO KEY UPDATE`, in id order.

**Not sent by a3 alone.** The module still has no timer, template or delivery
connection; an assembly composes those. The a3 source sends nothing by itself.

