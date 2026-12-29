# Changelog

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of inbox conversations failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## Web chat names the integrator at its door only (unreleased, not tested)

- `webchat/codes.py`, `limits.py` and `ratings.py` no longer import
  `dotmac_integration`: they refuse by the composed door, so the inbox loads
  without the integrator. No answer to a visitor changes.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: found. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.

## The word STOP says it writes (unreleased, not tested)

- The point `inbox.stop_word` declares that what it calls writes.

## "STOP" is passed on (unreleased, not tested)

- A message reading "STOP" and nothing else is told at `inbox.stop_word`.

## Says who writes (unreleased, not tested)

- Tells Sales the channel and address of a conversation (`sales.chat_contact`).

## Template-studio asked at its front door (unreleased, not tested)

- Functions by name instead of the module. No behaviour change.

## Conversations are asked, not read (unreleased, not tested)

- At the front door: `conversations_seen`, `last_said`, `said_already`,
  `why_not`, `send_reply`, `bind_who`, `bind_team_of`, `handed_on` and the three
  `install_*` hooks. `Conversation` leaves it: a table is no other module's to
  read. The customer link names party in its `joins`.

## Ticketing is loaded without its messages (unreleased, not tested)

- Asks `dotmac_ticketing.screens.told` (and `screens.points`), not
  `screens.notices`. No behaviour change.

## Files asked at the front door (unreleased, not tested)

- The screens take their file names from `dotmac_files`. No behaviour change.

## Customer accounts are asked of customers (unreleased, not tested)

- Same rows as before; no table of customers is read here any more.

## The portal reply is contributed (unreleased, not tested)

- `portal_link.py` has no `install()`: loading the link is enough.

## Web chat's timed work is part of the screens (unreleased, not tested)

- Mailing a missed answer and removing old unlinked chats stand in `screens/`, which declares the records module they use. The job keeps its code, so stored runs and settings stay.

## A code is dated by the longest it can work (unreleased, not tested)

- Lowering "Minutes a code works" after a restore doesn't make an old code pass.

## A resolved conversation is not told of as waiting (unreleased, not tested)

The escalation telling is answered "not open" for it (D-1684).

## Its figures say they hold no money (unreleased, not tested)

- D-1717.

## Party is used by its front door (unreleased, not tested)

- What this module takes from Party (the openers' rights) comes from `dotmac_party` itself.

## What must always arrive (unreleased, not tested)

The web chat code that confirms an address: nobody can choose not to get it
(`may_opt_out=False`, D-1391). An administrator can still switch the whole
message off. A choice made before stops counting.

## An escalation raised by an event is offered (unreleased, not tested)

The unanswered-conversation warning is offered on the Escalations page: until now
no policy could be made for it, so nobody was warned (D-1423; not tested).
## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).

## Unreleased (not tested)

- The first-answer figure counts only a message that was really sent; a failed send no
  longer counts. From now on: what was counted stays. The list's hours to the first answer
  follow the same rule (not tested).

- Says to sales when the customer first wrote and the first message a person really
  sent (not tested).

- Needs kernel 0.1.0a115: its definitions and pages use parts first in that kernel; `conflict_savepoint` comes from `dotmac_kernel.transactions` (not tested).

## 0.1.0a3 — 2026-11-04 — prepared, unpublished

- The silence warning counts by a company calendar (setting).

- Adds append-only provider transport-message correlations supporting multiple
  global or account-scoped aliases per message, with typed historical import.
- Adds an explicit typed snooze-until-reply lifecycle state.
- Adds conflict-safe late binding for transport observation references.
- Adds opaque product-supplied thread and message identities without making
  product principals or provider transport part of Inbox authority.
- Adds typed tenant-scoped conversation and message reads with closed filters,
  bounded opaque keyset cursors, and deterministic UUID tie-break ordering.
- Adds a separate recent-message read that returns the newest bounded page and
  walks toward older messages with a scope-bound `before_cursor`, while keeping
  every returned page in ascending display order.
- Records indexed message-content search as an adoption gate rather than
  shipping an unindexed cross-product scan; contact search remains product-owned.
- Allocates this accumulated capability slice as the next public prerelease;
  publication, registry install-back verification, tagging, and the immutable
  release record remain owned by the protected module-release workflow.

## 0.1.0a2 — 2026-08-23

- Adds typed `import_conversation`, `import_message` and `import_read_state`
  adoption seams that preserve source UUIDs and timestamps without replaying
  live lifecycle consequences.
- Makes only an exact historical replay idempotent. Reusing a source id,
  canonical thread, message key or actor cursor for different facts fails as a
  typed conflict.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32479035261`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_inbox` lineage with forced RLS from revision 1.
- Owns conversation threads, ordered messages, lifecycle transitions, channel
  traits, provider-neutral message identity, and per-operator read cursors.
- Makes thread creation and exact message redelivery idempotent through the
  kernel conflict savepoint; a reused message key with different content is a
  typed conflict rather than a replay.
- Keeps connector transport, delivery, identity resolution, assignment,
  routing, attachments, realtime, templates, and product consequences outside
  the module.
