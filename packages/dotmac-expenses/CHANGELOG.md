# Changelog

## The rate stands on the cash advances (unreleased, not run)

- D-2578: ex_0011 named the table `cash_advances`; it is `expense_cash_advances`.
  Corrected in place: never released.

## Only public names of Approvals and Banking (unreleased, not tested)

- The manifest, ex_0013 and paying from a bank account no longer reach inside them.

## A card's file is checked against its currency (unreleased, not tested)

- D-2483: an amount with more decimals than the card's currency has, or ours for
  what the bank charged, is refused in the preview. It was called good there and
  refused when loaded.

## A receipt is taken from the file its line holds (unreleased, not tested)

- D-2468: a file added to one's own claim line, and the receipt of a received
  claim, are read from the line's link to the file. Both ended in an error.

## Steps say `public` (unreleased, not tested)

- D-2444: ex_0005, ex_0015 and ex_0016 named `tenants` or `parties` without a schema, which
  holds only while `public` comes first. Corrected in place: never released.

## Without Banking's records nothing is paid by hand (unreleased, not tested)

- D-1970: released without Banking while the database keeps it, a claim or
  advance is not paid by hand or taken back: a bank file may be out.
  **Narrowing.**

## The same receipt after the approval is told (unreleased, not tested)

- D-1969: after the approval, or "It was paid", every receipt that is on no
  line of a received claim is compared with every other claim, also a paid one
  and also where the file comes long after. The other claim is named to the
  approvers and to who records payments (notice `expenses.same_receipt`, once
  per claim and receipt); what is not paid stays held. Nothing is paid, taken
  back or deducted by itself.
- "These are different expenses" (right `expenses.claim_received.compare`,
  not on one's own claim, either of the two, while somebody else holds the
  right) records who said so and why, and lifts the hold for
  that pair and receipt. **Widening.**
- Held also where the claim's lines were changed here, and where its receipt
  is on its own line while another sent claim holds it on none.
  **Narrowing.**
- Two claims that get the same receipt at the same moment are compared one
  after the other. Asking whether a claim is held waits on nothing.
- D-2075: a claim taken back after its payment was undone (liability written
  down to nothing) no longer holds its receipt against another claim, unless it
  was paid in another application. **Widening.** It is no longer said to be
  held either, and no notice says so.
- Step `ex_0024_same_receipt`: three nullable columns on the received claim.

## A typed claim that is with another application is said (unreleased, not tested)

- D-1917: where "It was paid" finds the receipt on a claim typed here that was
  sent to another application to be paid, the note says it is with that
  application and to ask them to refuse it. Words only; no amount changes.
- D-1977: where that application has already paid it, the note says so and to
  ask for the money back; paid in part, also to ask them to stop the rest.

## Paid there above what is approved is owed back (unreleased, not tested)

- D-1925: a received claim paid in the other application is not approved on a
  line already paid to that person here; the approver lowers it to nothing, or
  rejects the claim where every line is such. What was paid above what is
  approved is then recorded once, as money the person owes (an advance of the
  kind "Paid twice", step `ex_0023_paid_twice`): Dr advances to staff, Cr the
  account it left. No cost, no VAT. **Narrowing:** approving a double line.
  **Widening:** rejecting a claim paid there where all of it was paid here.
- The press says who will owe how much and the entry before it is made, and
  asks no amount: all of what is unrecorded is owed. An approval taken back
  opens the press again, and what a standing debt leaves unrecorded is said.
  **Widening:** the press after an approval was taken back.

## A claim paid there stays so (unreleased, not tested)

- D-1924: a received claim paid in the other application keeps that mark after
  its payment is recorded here. Taking the record back lets it be recorded
  again by hand; no bank file and no advance pays it. **Narrowing.**

## A claim paid there is still recorded (unreleased, not tested)

- D-1916: a received claim paid in the other application is approved and its
  payment recorded also where a late receipt stands on a claim here. That other
  one stays held. **Widening.**

## After MONEY's reading of the restore work (unreleased, not tested)

- The claim and advance number series are declared, so that each can be
  answered for after a restore (D-1902).

## One receipt, typed and received: not paid twice (unreleased, not tested)

- D-1900: a claim typed here whose receipt is held by a received claim (handed
  in, or said to be paid before a restore) is not approved, and if it is
  approved already no bank file, hand payment or advance pays it. "It was paid"
  notes on the received claim that the receipt stands on another claim here.
  **Narrowing.**

## A claim paid before a restore holds its receipt (unreleased, not tested)

- D-1897: a receipt on a received claim said to be paid already is refused on
  another claim. **Narrowing.**

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _take_back_advance,
  _take_back_claim_payment, _take_back_use, _withdraw, models.py,
  new_own_claim, request_advance, use_advance. In a company ahead of world
  time, between midnight and one o'clock: a date of today is taken where it
  was refused as later than today (wider), and what ended yesterday counts as
  ended (narrower). Stored moments and days already stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in:
  _historical_usage, _money, book_approved_claim, kept_rate, paying_rate. Only
  new figures; none already agreed, stored or posted changes.

## A claim paid before a restore holds its receipt (unreleased, not tested)

- D-1897: a receipt on a received claim said to be paid already is refused on
  another claim. **Narrowing.**

## A receipt that arrives late is not claimed twice (unreleased, not tested)

- D-1884: a receipt that is on a handed-in claim another application sent, and on
  no line of it yet (it arrived after the approval), is refused on another claim,
  with or without company cards. **Narrowing.** Read from Files by content
  (`dotmac_files.links.records_with_content`, a new read).
- D-1889: the approver is told of every receipt the lines name that is not on
  the claim: not sent, refused here, on its way, being added.
- D-1890: a receipt that was taken is no longer called "not sent" when the
  sender's list gets shorter.
- A late receipt's note keeps what the received claim's note said before.

## A claim another application sent, and its receipts (unreleased, not tested)

- D-1876: receipts its lines name but the sender did not send are said on the
  received claim and to the approver before the vote. Whether it may be approved
  follows the category's own setting (receipt needed; refuse or warn).
- Receipts that arrive after the hand-in: an open approval ends, the claim is
  handed in again with them (votes already given are dropped). Already used on
  another claim: approving is refused. Already approved: only noted.
- D-1877: one receipt for a claim typed here and one sent is refused also where
  there are no company cards, in either order. Two typed claims: as before.
- The refusal names the other claim's number only to who may see it.
- **Narrowing:** the two refusals above; approving while a late receipt is used
  elsewhere; on PostgreSQL two attaches of one file now wait for each other.
- **Widening:** files are also fetched for a claim already handed in; the job may
  give such a claim back to draft on the ground it hands in by (no right added).

## Actions that always ended in an error (unreleased, not tested)

- D-1820: an approver can open a receipt where the claim waits.

## People can be chosen (unreleased, not tested)

- D-1819: the choice of people named a party kind that does not exist.
  It offers persons employed here only, all of them, never a customer.

## The file of daily work (unreleased, not tested)

- Its load is `daily`: automations and outside addresses act as if typed.

## The answer per claim is written whole (unreleased, not tested)

Made by its class and brought up with `db.merge`; an unchanged row is not
written. The same values as before.

## Writes by field name name their record (unreleased, not tested)

Loops of `setattr` become the kernel's `write_fields`, which names the record and
never writes its status. Nothing else changes.

## Approvals is used by its front door (unreleased, not tested)

- A claim's or advance's approvals are asked of Approvals; nothing here reads its tables.

## Imports is used by its front door (unreleased, not tested)

- What this module takes from Imports comes from `dotmac_imports` itself.

## Banking is used by its front door (unreleased, not tested)

- What this module takes from Banking comes from `dotmac_banking` itself.

## Template Studio is used by its front door (unreleased, not tested)

- What this module takes from Template Studio comes from `dotmac_template_studio` itself.

## Writes by field name name their record (unreleased, not tested)

Loops of `setattr` become the kernel's `write_fields`, which names the record and
never writes its status. Nothing else changes.

## The claim share tables say who writes them (unreleased, not tested)

The claim shares and the receiving mark say who writes them and that no row is removed; `expenses.staff` says who sees what it gives. Three writes of a received claim's standing are now seen to be by the named movers.

## Another application is told no id it never had (unreleased, not tested)

The lists of claims to pay and claims received no longer name the claims of other applications as left out: a claim never moves.

## Jobs of the other application (unreleased, not tested)

- A claim line may name a job of the other application; a submitted line keeps it, and now also its visit, project, vehicle and VAT (D-1361, D-1435). Migration `ex_0022_other_work`.

## Claims approved in another application are paid here (unreleased, not tested)

The list `claims_to_pay` of another application is read (a flow, off until
turned on). A claim is matched by our own staff id and by "Categories from
another application" (ex_0021; asked once per category of theirs), then made as
one claim of ours with its receipts and handed in here: the approval there
counts as the first of two, one vote here is always needed. It is paid by the
existing roads. Answers (`claim_answers`): waiting, booked, part_paid, paid,
refused. Nobody changes, cancels or reopens such a claim here. One refused
there after it came is neither approved, booked nor paid here. One said paid
there is approved, not rejected, and the payment recorded by hand: no bank file
and no advance, and nothing new is answered until it is recorded. A received
claim is never sent on to another application, and its claimant never counts as
one of its approvers. Its claimant names the bank account once, any time until
it is paid. After a restore, what was approved before is compared by a
person first.

What a person says at the making side is never overwritten by a later answer of
the other application: it only warns (P1). "It was paid there" takes no less
than what was already said paid, and no day to come (P2). The opening-balance
road makes no debt for a claim paid elsewhere (P3).

## Claims paid by another application: where they are made (unreleased, not tested)

"Who pays staff claims" (off): while it names an application, an approved claim
goes on the list `claims_to_pay` by that application's staff ids, with its
receipts and what was typed at each line (the approver there needs it), and
nothing is booked or paid here. Its answers (`claim_answers`) are
shown on the claim; only its "refused" takes the approval back, by a job.
Migration ex_0021. The paying side is not built yet.

"Pay staff claims here again" works at once, for claims approved from then on. A
claim handed in while they paid had one approver asked here and is never booked
here on that one: it is sent back and handed in again. Where an application no
longer answers, a person says of each of its claims "It was paid there" or "It
was not paid there", after comparing with the bank. A refusal stays one.

## A claim approved in another application (unreleased, not tested)

The claim process knows `approved_there`: that approval counts as the first of
two, and one vote here is always needed, by neither the claimant nor who approved
there, whatever the process's stored choices say (D-1364).

## Receipts of claim lines are guarded (unreleased, not tested)

- The guard names `expenses.claim_line`, what the files hang under. Whoever it
  is the turn of to decide a claim opens a line's receipt; a reader of claim
  lines who may not read claims no longer does. A line's own file is released
  again when its receipt or line is taken away.
- A receipt recorded by a command (`attach_receipt`,
  `attach_stored_receipt`) is held by its claim line, so it opens from the
  claim page. `attach_receipt` now refuses a file that is not available or that
  another record holds.

## The company's day for a claim's cost (unreleased, not tested)

An approval, or its reversal, is booked on the company's day, not the UTC one
(D-1395).

## Company cards (unreleased, not tested)

- Says what is still open: claims waiting, money owed to staff, advances, cards
  held and card spending to explain.
- A claim with an accepted reason instead of a receipt can be taken into the
  books. Approvers open receipts where they decide. A purchase with several
  parts is refunded part by part (ex_0019). Lines settled before the books can
  be said so. Long numbers are masked or refused on card lines.
- A card line can be said to be in the opening balance (nothing booked, who said
  it is kept). Part refunds, with cost and tax in proportion (ex_0018). The
  account for card spending to explain must be its own. A card is handed out
  only where somebody would approve.
- No card where the waiting account is kept in one currency; what rounding leaves on a foreign line goes to the exchange difference account with the line; a refund's tax is taken back in a month not filed.
- A card is not added without its accounts and somebody who may approve its claims.
- A card in another currency with a bank account brings in one line at a time, with what was charged; a doubtful bank line is left out.
- A line from before the books is booked ("Book it") before a claim, debt, refund or repayment takes it; only a month that takes no entry moves a line to a later day.
- The same amount claimed by card and own money is shown to the approver side by side, and needs approvers.
- The money check states a card line as it was booked, currency by currency. The waiting account is never revalued and can't be named to be.
- A claim paid by company card is not rewritten whole (its lines would lose their card lines).
- Database keys between card lines and what explains them, and to their holder (ex_0017).
- The same purchase claimed with card and own money is seen at hand-in, in both directions (ex_0016).
- A line with an uncovered rest is to explain; month close and the late list count everything not taken off the waiting account; "taken in twice" names the line it doubles.
- Whoever explained a line approves none of its claim; a card claim is refused where the process asks nobody. A leaver's card claim is handed in by who explained it or a card manager.
- A refunded claim can't be cancelled; a repayment taken back reopens its card line; your own private debt is repaid by someone else's record; a wrong refund match of unclaimed purchases can be undone.
- A card in another currency is booked at the amount the bank charged (statement column "Charged in our currency"); no rate is looked up. A refund is compared in the card's currency; the difference goes to `card_rate_account_id`.
- A refund matched by mistake can be undone, claimed or not: counter-booked that day, its tax counted again in a month whose return isn't filed.
- Long numbers in bank words are masked; ending a holding frees later unexplained lines; "Our payment to the card company".
- A card in another currency is booked in that currency; with a bank account its ledger account is that account's; a bank line brought to the wrong card is taken off with "Not of this card".
- Every expense record says how it ends, every advance step what undoes it (stage 12.4).
- A card holding ends on the holder's last working day, where people says who left; the card then waits for the card manager.
- A holder sees their lines to explain or prove under "What waits for me" after `card_holder_days`.
- A card statement is taken in from a file through imports (extra `statements`); the same statement again is refused.
- `card_categories`: what a card may be used for. Lines booked in a later month are listed at month close.
- Cards, their holders in time and statement lines (`ex_0015`). Only the last four digits of a card are kept.
- Each line is booked on its own day between the card account and "Card spending to explain"; a claim paid by company card, private spending, a refund or a repayment takes it from there.
- A claim paid by company card owes nobody, takes the second approver whatever its amount, and is never lowered.
- Private spending is its own kind of advance: never paid out, so never in a bank file.
- With banking, a card's lines can come from its bank account (link `expenses_banking`, off until switched on).
- New rights, to administrators: `expenses.cards.read`, `expenses.cards.manage`, `expenses.cards.statement`.

## Unreleased

- A leaver's claim counts as come back only where it was sent back or expired, not where its approval was ended on purpose; the keeper's message no longer says an advance can be handed in (D-1016; not tested).
- The amount of a draft cash advance can be changed by its person or who asked for it (after "Send back" too); the next hand-in asks approval from the start (not tested).
- Says which ledger accounts expenses books on, so accounting doesn't move or retire one in use (not tested).
- Says how its records end and how its steps are undone, for the register (not
  tested).
- The approve pages of a claim and an advance take what may be lowered from
  the shared decision; an advance left as shown is decided by it (not tested).
- The approval page of a claim decides by the shared decision, so what was seen and allowed is kept and the claimant is told.

## Unreleased (needs a new version before it can be published)

- The daily tax check counts the tax of claims. What the tax register would refuse is said in words, already when the claim is handed in.
- With the tax register composed, the VAT of a receipt is claimed only where its category names the tax, in the company's currency; what is claimed goes in the register and a cancelled claim takes it back (`ex_0014`). Writing a cancelled claim down takes its VAT off the VAT account, not off the cost.
- An undecided claim or advance says when the secondary approver, or approval altogether, is switched off: who decides now, who switched it off and when.
- A claimant with no manager and no fallback approver waits in both steps; the claim is no longer refused as one person twice.
- An undecided claim or advance says when the secondary approver, or approval altogether, is switched off: who decides now, who switched it off and when.
- Secondary approver: another currency is compared with the starting amount at the day's rate (no rate: asked); a claimant never counts as one of two, also where one step asks two; `ex_0013` records its version in the history as the system's.
- A claim or advance that nobody can approve waits, says why on its page and is put to who chooses approvers; it never passes by itself.
- A kept claim or advance process with one approval gets a secondary approver at the upgrade, the same role or the next manager up, labelled for an administrator to check; runs under way are untouched (`ex_0013_secondary_step`).
- A foreign claim or advance paid at another rate books the difference to
  currency gain and loss (not tested).
- A category says whether a line over its limit, or without its receipt, is
  refused (the start) or warned with a reason on the line (`ex_0012_category_beyond`;
  not tested).
- A claim and an advance have an approver and a secondary approver (a setting,
  on; from an amount): two people, neither the claimant; one approval process
  with two steps, shown on the record (not tested).
- A claim or advance in another currency is booked at the company's rate of
  its day, kept on it (`ex_0011_kept_rates`; not tested).
- A policy rule's "applies to" is a role, matched with the claimant's; the
  claim's page lists what the limits found (not tested).
- An approver may allow less per claim line, or less of an advance, with a reason
  the requester sees; it only goes down from one approver to the next.
- A draft claim is changed on its own page; its receipts are added again.
- Paying by hand picks the bank or cash account from a list by name.
- Pages: my claims and advances (claim with lines and receipts), paying by
  hand; lists, record pages and buttons from definitions; claims and advances
  wait in the approvals inbox. A claim or advance change is audited, so
  `tenant_audit_log.v1` is required.
- Advances are approved by the approval process `expense.advance` (somebody
  else by default); `decide_advance` is gone.
- VAT per claim line, booked apart only when `claim_input_vat` is `immediate`.
- A bank payment is booked to the ledger account of the bank account the file
  paid from; `proposed_bank_account_id` only proposes one.
- An approved claim is booked in the same save when the application binds a
  ledger: each category to its account. Cash advances, their use against claims
  and repayment, payee accounts, and both as bank payment sources
  (`bank_pay.module_paid_by_bank`). Migration `ex_0005_advances_and_payees`.
- Requires `dotmac-numbering >= 0.1.0a8`, the version that offers `ensure_series`.
- Requires `dotmac-files >= 0.1.0a8` and declares `files` on the manifest.
- Add `AttachStoredReceipt` and `attach_stored_receipt`: the receipt's name,
  type, size and hash come from files, which refuses a file of another tenant,
  a missing or unavailable one and one already in use.
- `revise_claim` releases the files of the receipts it removes.
- **Breaking:** `attach_receipt` and `attach_stored_receipt` require
  `actor_party_id`. Only the claimant may attach, and only a file they
  uploaded; a file with no recorded uploader is refused.
- `attach_receipt` still trusts the caller's name, size and hash and records no
  link, so files it names can still be deleted.
- Claims submitted with `submit_claim_for_approval` start an approval process
  (`CLAIM_PROCESS`); `vote_on_claim` applies the decision with the last vote and
  checks the claim's limits and content at every approval. Own approval, repeat
  approvers and "no approval needed" are the process's settings (own approval is
  off by default). A submission may name the people the process lets it choose.
- Approvers' authority limits (set in approvals) are measured against the
  claim's total. With no limit set, none applies.
- `vote_on_claim` and `complete_claim_task` require `shown`: the run and content
  the person saw.
- Add `reconcile_claim` for a claim whose run was cancelled or finished
  elsewhere.
- **Breaking:** a positive liability adjustment may not raise the liability
  above the claim's approved total.
- Spending limits count claims and requests in the item's currency only.
- Receipts lock the claim before the line, as a vote does.
- Importing claims with numbers of the `EXP-YYYY-NNNNNN` form: the import tool
  must advance the `expense.claim` series past them
  (`dotmac_numbering.advance_to_at_least`), or new numbers collide.
- **Release blocker:** the floors must be raised to the approvals and numbering
  versions that ship `start_run`, `Shown`, `lock_run` and `ensure_series`; no
  published version does.
- Expense requests are numbered (`expense.request`) and decided through their own
  approval process (`REQUEST_PROCESS`, permission `expenses.requests.approve`).
  **Breaking:** `submit_request` and `apply_request_decision` are removed.
  `ex_0004` adds `expense_requests.approval_run_id`.
- A claim from an approved request goes to approval like any other. The
  process setting `skip_within_approved` lets one within the request, category
  by category, pass without a second approval; above it `above_approved`
  applies. A spending rule that requires approval still sends it to an
  approver, and so does an earlier rejection of the claim. The request counts
  only if somebody approved it; the claimant's own approval counts only where
  claims allow approving one's own.
- `CreateClaim.reference` may be `None`: the number comes from the
  `expense.claim` series.
- **Breaking:** `submit_claim` and `apply_claim_decision` are removed; a claim
  is decided only through its approval process. See `COMPATIBILITY.md`.
- `ex_0003` adds `expense_claims.approval_run_id`. New dependencies:
  `dotmac-approvals` and `dotmac-numbering`; new permission
  `expenses.claims.approve`; kernel floor `0.1.0a106`.

## 0.1.0a2 — declared, unpublished

Source successor to published 0.1.0a1 (ERP v2 cutover). It adds the staff claim
liability lifecycle; publication goes through the authorized release lane with a
verified release record. This entry is not publication evidence.

- Add `claim_liabilities` and its lines, settlements, bank-return reversals,
  adjustments, acceptance reversals, historical receipts and accounting
  receipts (additive migration `ex_0002_claim_liabilities`; `ex_0001` bytes
  unchanged; downgrade refuses once any row exists).
- Add `accept_claim_for_reimbursement`, `reverse_claim_acceptance`,
  `record_claim_settlement`, `reverse_claim_settlement`,
  `adjust_claim_liability` and `record_claim_accounting_receipt`; status is
  derived from the amounts and held by CHECKs.
- Add the sealed consequence builders (Dr expense / Cr claims payable on
  acceptance), the per-employee balance and the claims-payable control total.
- Add the `expenses.claim_input_vat` setting declaration (`none` default,
  `immediate`; the assembly resolves the account), frozen on the liability at acceptance.
- Add `admit_historical_claim_liability` (0 GL, verifier-bound).
- `withdraw_claim_approval` now refuses (`claim_has_liability`) while a live
  liability exists.
- `ExpensesError` gains an optional machine-readable `code`.
- The kernel floor rises to a103 (`semantic_encoding`).

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32478753869`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Add tenant expense categories, versioned policy rules and append-only
  evaluation evidence.
- Add expense requests/lines, claims/lines and receipt metadata around opaque
  file references.
- Add guarded submission and approval-observation lifecycle plus derived
  reimbursement eligibility.
- Add canonical complete-snapshot revision for draft requests and claims,
  including rejected claims returned to draft.
- Add the `ex` migration lineage with forced tenant RLS and immutable evidence
  guards.
