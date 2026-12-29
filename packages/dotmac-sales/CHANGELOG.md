# Changelog — dotmac-sales

## The step waits for its last need alone (unreleased, not run)

- D-2607: sa_0002 named needs that another of its needs already implies, and an
  upgrade could break off on it. It still asks the database for all of them, and
  the same steps come before it. Corrected in place: never released.

## An order line's "Running" names the subscription only to its readers (unreleased, not tested)

- D-1007: the column shows the subscription number and what happens to money
  only to who holds `subscriptions.subscription.read`; other order readers see
  "Running". Narrower. `running_right` on a line maker says which right.

## Calls the type check could not follow, and presses (unreleased, not tested)

- "Deliver without a yes from coverage" shows only on an order that coverage holds (it showed on every confirmed order and refused). Narrowing: that. Widening: none.
- D-1869: "Agree the new total" saves (every press ended in an error); it writes its own audit line with why, how the customer agreed, and the old and new figures, under the action `sales.order.agree_tax`, now declared and worded. Widening: the press works, under the right it already asked. No amount is worked out differently.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: a follow-up is done in time by the company's day it was done on, and
  overdue by the company's day (it took the server's). The expected month of a
  lead is the month in the company's zone. A follow-up's task is due at 16:00
  company time (was 16:00 world time); new tasks only.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _accept,
  _heard_options, _source_named, _values, capture_enquiry, send_served, state,
  tell. In a company ahead of world time, between midnight and one o'clock: a
  date of today is taken where it was refused as later than today (wider), and
  what ended yesterday counts as ended (narrower). Stored moments and days
  already stored stay as they are.

## Actions that always ended in an error (unreleased, not tested)

- D-1823: the channels offered for an enquiry are named.

## A confirmed order held for coverage can be let go by a person (unreleased, not tested)

- D-1844: "Deliver without a yes from coverage" on a confirmed order whose lines still wait, with a customer and a reason, under `sales.order.confirm`. WIDENING: the hold is overruled by a person, with reason and name kept. "Waits for" names such an order. Audit action `sales.order.deliver_anyway`.

## A coverage check per offer (unreleased, not tested)

- What is sold says whether its order needs a yes from coverage; the company
  setting is the rule where it says nothing. NARROWING: a plan marked "needed"
  is held even with the setting off. WIDENING: with the setting on, an order of
  plans all marked "not needed" goes on. A decided "no" holds as before.

## Template-studio asked at its front door (unreleased, not tested)

- Functions by name instead of the module. No behaviour change.

## Names asked at the front door (unreleased, not tested)

- Files, imports, forms and document-rendering names come from the owner's
  front door. No behaviour change.

## Resellers and "sold to" are declared points (unreleased, not tested)

- `sales.sold_to`, `sales.reseller_unlinked`, `sales.reseller_would_see`, `sales.reseller_link`,
  in place of lists a link wrote into. Only a running link answers.

## Who is reached for a customer is asked of customers (unreleased, not tested)

- The same people as before; no table of customers or party is read for it.

## Customer accounts are asked of customers (unreleased, not tested)

- Accounts are asked of customers; who is reached for one is still read (next).

## An ended number recognises nobody (unreleased, not tested)

- D-1600: an enquiry by a number somebody no longer has isn't given to them.

## Asks party who was merged in (unreleased, not tested)

## Quote, order and lead statuses name their step (unreleased, not tested)

Sending, accepting, cancelling, losing and reopening write the status inside
`acting` with the declared step. Nothing else changes.

## A draft quote does not expire (unreleased, not tested)

`transition_quote` let a draft expire, by no declared step. Refused now; nothing
in the product asked for it.

## Days of an unpaid order count from the history (unreleased, not tested)

- A new number of days, a changed default too, counts from `holds_since`, no longer from a stored row's day (D-1667).

## A follow-up on a lead asks the lead's right (unreleased, not tested)

D-1769, widening: whoever may change a lead plans a follow-up on it, by hand or by a rule, without a Projects right. Whoever has the lead needs staff pages, no longer the right to see tasks.

## A leaver's leads, said by sales (unreleased, not tested)

- The `people_sales` link is sales' own now: same code, right and sentences. In
  "Still to hand over" the sort "Lead" may stand at another place.

## The order behind a sold project or visit (unreleased, not tested)

- The links `projects_sale_customer` and `work_orders_sale_customer` are sales' own now
  (rule: connections run one way). Same codes, same answer.

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: Linking an order's customer to the reseller can be confirmed.

## A confirm link brings no address back (unreleased, not tested)

- The press on "confirm your yes" works only while the address is still in use
  on the lead's person. One corrected, ended or moved since is refused, and a
  message still waiting is not sent.
- Such a message leaves the waiting list and is not counted in the day's number,
  and the lead's "Marketing yes not counted" says the address or number is not
  in use on the person's page.

## "They agreed to offers" on an enquiry (unreleased, not tested)

- A person records a yes for one connected channel, with how it was given. It is
  refused where it would not count. The audit line has channel and how, never
  the number.

## A yes per channel from the public form (unreleased, not tested)

- The public lead form says which channel was ticked. A yes on a channel that
  sends to a number is never taken from the form itself: one message by that
  channel carries a link, and the press there gives that channel only.
- New links and messages for SMS and WhatsApp; the message names the day and
  the channel.
- A later connector's channel to a number gets no box while no link exists
  for it.
- Step `sa_0035_yes_asked_channel`: the channels a number was asked about; each
  message counts in the day's number.

## One maker of a yes (unreleased, not tested)

- Every yes an enquiry carries, for every channel, is written by Party's
  `say_yes`: an address the person had no row for gets one, only claimed.

## A yes is per channel (unreleased, not tested)

- A lead form's own consent can be matched to SMS or to WhatsApp.
- A yes given with a phone number marks the phone only, never the number's SMS or WhatsApp.

## 0.1.0a2 — unreleased

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: Linking an order's customer to the reseller can be confirmed.

## 0.1.0a2 — unreleased

- A lead made from a conversation is counted for the campaign of the mailing the
  writer replies to, unless a code, an advert or the campaign they heard of says
  another (not tested).
- 'Add an item' on a draft quote, where a module that keeps goods is composed: the
  item is chosen by name and code, the price is typed, and the line names the item,
  so it is held for the order (D-1491; not tested).
- D-1444: the setting "Hold a paid order when coverage is not known", off at the
  start. Such an order waits for a person, who goes ahead with a reason; no
  payment is refused (not tested).
- D-1511: a paid order a person lets go on is no longer kept as "confirmed
  without payment", so money taken back holds it again; the button's warning
  says so (not tested).
- A lead made from a conversation is counted for the campaign of the mailing the
  writer replies to, unless a code, an advert or the campaign they heard of says
  another (not tested).


- A customer who has paid for a place that turns out not to be served is told
  once; before, only staff were (D-1298, not tested).

- When an agreed line is not taken by whoever charges it, the lead's owner is told once
  (not tested).

- A draft or sent quote says to staff, on its page and before 'Accept', when a plan
  line's price, place or customer no longer fit; the quote's price stays (not tested).

- 'Add a plan' on a draft quote: the plan is chosen from the plans sold; the line takes
  its name and price then (not tested).

- A person's sent Inbox message counts as the lead's first contact, once; a lead made
  from a conversation takes the customer's first message as its enquiry time. A
  setting, on at the start (not tested).

- A quote accepted by link keeps the name typed there (`sa_0034`), and the owner's
  notice says who (not tested).
- A corrected quote sent the same day as an enquirer proved their address carries a
  link (the wait stays for addresses staff typed; not tested).
- 'Send the accept link again' on a sent quote: mailed only, within the codes-per-hour
  limit, and only where accept links are switched on (not tested).
- 'Lost' on a lead asks 'Withdraw the sent quotes too?' (opens ticked;
  `sales.lost_withdraws_quotes`); withdrawn quotes are rejected and their links end
  (not tested).
- A quote's page says where its e-mail goes and whether that address is confirmed, to
  who may send quotes (not tested).
- An enquiry keeps how they heard of us (a lead source, a running campaign, a
  referral code), from staff and, with `sales.public_asks_heard`, from a public form
  (`sa_0028`, not tested).
- A visitor's forms send at most `sales.yes_asks_a_visitor` messages a day asking to
  confirm a yes; those left out by the day's number are asked later, and the enquiry
  says why one was not asked (`sa_0027`, not tested).
- Held money is not counted as a payment that may be for an order (D-599 H3; not
  tested).

- Several coverage owners go together: any yes is yes, no only when all say no, else to be checked (not tested).

- A coverage answerer may have no opinion (not tested).

- Says what of a sales order may be told to an outside address: number and status.

- An installation line says which plan line it installs; one plan is taken, with
  several staff choose and the order says so (`sa_0007`, not tested).
- `AcceptedQuoteHandoffV1.from_payload(payload)`: strict parser and digest
  verifier for the accepted-quote wire payload. It refuses unknown or missing
  keys, non-canonical UUIDs, timestamps and decimal strings, ambiguous line
  identity or order, and any digest that does not match the re-encoded object,
  raising `InvalidAcceptedQuotePayload`.
- `ACCEPTED_QUOTE_DIGEST_DOMAIN_V1` and `ACCEPTED_QUOTE_EVENT_V1` are now
  top-level exports; the digest domain literal and the wire payload are
  unchanged. No migration or model change.
- Producer: `_allocate` never yields a negative share; the remainder goes to
  the last positively weighted line, so a zero-price last line no longer absorbs
  a negative discount or tax residue. Quote totals and HALF_UP rounding are
  unchanged, but per-line discount and tax
  splits change in defective edge cases only: a trailing zero-weight line that
  absorbed a residue, any negative share, and (new) a share larger than its own
  line, which is spilled back into earlier lines. Drafts authored under the
  earlier allocation keep their stored splits until a discount change
  recalculates them; accepting such a draft is refused if the parser would
  refuse the result.
- `accept_quote` round-trips the exact wire payload through
  `AcceptedQuoteHandoffV1.from_payload` before staging, so a naive clock or a
  port returning a non-string actor kind, id or label is refused with
  `AcceptedQuoteInvariantViolation` and no event. An accepted Quote with no
  stored event is refused with `AcceptedQuoteWithoutEvent` (imported history is
  never turned into an event). Producer currency is ASCII `[A-Z]{3}`.
- Parser: after digest verification it refuses `invalid_currency`,
  `non_contiguous_line_positions`, `invalid_money_scale` (money fields carry
  exactly two decimals), `negative_amount` (also unit_price < 0),
  `invalid_quantity` (quantity <= 0; not recalculable, so it gets the re-author
  advice), the root/line
  mismatches `subtotal_mismatch`, `discount_total_mismatch` and
  `tax_total_mismatch`, `line_amount_mismatch` (amount = gross - discount +
  tax) and `line_total_mismatch`. `InvalidAcceptedQuotePayload.reason` carries
  the token.
- `ACCEPTED_QUOTE_PAYLOAD_REASONS`: the fixed, exported set of every reason
  the parser can raise.
- `dotmac_sales.testing.accepted_quote_vectors`: NGN 241.89 known-answer
  vector, changed-content and bad-digest variants.
- `dotmac_sales.testing.accepted_quote_vectors` V2: a cross-product quote with
  opaque explicit refs on both lines and subject, single-rate tax and non-zero
  discount shares on both lines, plus changed-content (stale and recomputed
  digest) and second-event variants. V1 is unchanged. The subject constants are
  named `ACCEPTED_QUOTE_VECTOR_V2_SUBJECT_KIND` and `..._SUBJECT_OPAQUE_ID`.

Allocated version; not yet published. Publication is a separate
`workflow_dispatch` of `release-module.yml`, and no consumer adoption is implied.

## 0.1.0a1

- Product-first port of Sub's Pipeline, Stage, Lead and Quote behavior.
- Versioned, product-neutral `AcceptedQuoteHandoffV1` boundary.
- Exactly-once acceptance through the kernel ledger and transactional outbox.
- Tenant-only `sa` lineage with FORCEd RLS and database-enforced accepted-Quote
  immutability.

This version is not release evidence until all focused Postgres and repo gates pass.
