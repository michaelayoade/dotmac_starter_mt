# Changelog — dotmac-payables

## Composed for the flows without the integrator (unreleased, not run)

- `with_suppliers`, `with_contractor_work`, `with_contractor_answers`,
  `with_contractor_invoices` and `with_contractor_invoice_answers` are in
  `feeds_composed`, which imports no other module. In the files of the flows they
  made payables by itself ask for the integrator.

## By hand or in a bank file, said at approval (unreleased, not tested)

- Approving a payment asks how it is paid, where Banking runs. A bank file offers
  only what was approved for it, and "Paid by hand" refuses that; another way is
  cancel and approve again. Payments approved before this are paid by hand.
- A bank reference is used once for each bank account, and once in the company
  where the account is not known, over payments and advances; capitals and spaces
  don't count (`pa_0036`). It was once for each "Paid from" as typed. Advances
  paid before this have no compared reference: one of theirs can be used again.
- "Paid by hand" asks the bank's reference and opens with what the payment says; what
  is said there is on the payment and in its history. An approved payment whose
  reference was used already could only be cancelled.

## A payment to a supplier's bank account can be approved (unreleased, not tested)

- D-2531: the table refused to approve a payment to a supplier with a bank account,
  and to record one the bank paid on another day or from another account
  (`pa_0035`). Everything else about a payment still can't be changed.

## Whether tax is withheld from suppliers is asked (unreleased, not tested)

- D-2164: the setting "The company withholds tax from suppliers" starts
  unanswered. Until it says yes or no, no payment or advance to a supplier is
  approved or made. Yes needs Tax and the authority, now chosen from a list.
- A payment keeps the answer, the authority and the base (`pa_0034`). One that was
  approved under another answer, or before this, is cancelled and prepared again.
- Tax is asked about a base of nothing too.
- Changing the answer, the authority or "Withhold tax on advances" needs the
  settings area's own right: whoever approves or pays suppliers doesn't choose it
  with that. **Narrowing.**
- Money that left before the planned day, with tax withheld, is recorded on the day
  it left. It was refused, and the line of the bank file stayed unknown.

## Payables without Banking and without Tax (unreleased, not tested)

- `banking` and `tax` are no longer required; the links `payables_banking` and
  `payables_tax` carry them (extras of the same names).
- Without Banking every payment is made by hand and no bank is asked or told; a
  refund from a supplier is refused, for it says which bank account it reached.
- Without Tax a bill is registered with its VAT as cost. Refused in words: VAT to
  claim, held VAT, tax to withhold, and moving a payment that withheld tax.

## A bill above its order is told at handing in (unreleased, not tested)

- D-2118: handing in asks for the explanation that booking asks for.

## What a cancelled return would bring back at the old price (unreleased, not tested)

- D-2116: `returns.held_dearer` for buying.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: the recognised moment of a settlement and of an opening credit is the
  company's midnight of its day (was world midnight), so a month cut counts it
  in its day's month. New rows only; stored moments stay. A tax line on a bill's
  page is dated the same way.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _admit_historical,
  _days, admit_historical_supplier_credit, operation, put_back. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in:
  _at_the_day_paid, _keep_rate, _rate_to_be, _summed. Only new figures; none
  already agreed, stored or posted changes.

## A supplier load says whether it made the company (unreleased, not tested)

- Each row of the load keeps the company and, only where the load made it, that it did.

## Bills ask their orders (unreleased, not tested)

- **Narrows:** a bill is asked for, approved and booked only on an approved, partly received, received or closed order; a bill waiting on another goes back with the reason. An advance on an order is paid only while the order is approved or partly received, for its supplier and currency; what a bank or provider reports as paid is still recorded (D-1688).
- What holds a purchase order's cancel is told to buying: bills waiting or booked, advances paid and not given back, contractors' papers (D-1689).
- Money checks list the booked bills and the advances left on an order that is not approved or is cancelled; nothing is changed (with D-1688).
- Two lists more: paid advances with something left whose supplier or currency is not their order's, and (to be read) those on a closed order.

## A change doesn't empty an account (unreleased, not tested)

- D-1793: the account of a bill, a supplier credit and their lines stays needed
  on a change (`kept_filled`). Narrowing: an API or import change that empties
  one is now refused too.

## A person who works alone is made on "New supplier" (unreleased, not tested)

- D-1581: the form asks "Company or person" and, for a person, the last name. Empty means company.
- Somebody like the new one is looked for among persons and companies both.

## Banking is used by its front door (unreleased, not tested)

- What this module takes from Banking comes from `dotmac_banking` itself.

## A further visit is not lost with a cancelled invoice (unreleased, not tested)

- D-1781: when the invoice that took our paid sheet's place is cancelled or
  reversed, only the sheet's own visits go back to the sheet; any other one is
  freed and can be billed again.
- **Narrows:** "Their invoice is for these visits" is refused on that invoice.
  Book it, then say "It is this booked bill" for the further visit.

## The standing of a visit to bill moves by declared moves (unreleased, not tested)

`SupplierVisit.standing` changes only along the declared moves; any other is
refused on every road. A new row is saved `waiting` first and is then given
`no_payee` or `salary`, so it has version 2.

## What another application is told is written whole (unreleased, not tested)

The received work line and the three published lists (work, answers per visit,
answers per invoice) are made whole by their class and brought up with
`db.merge`; an unchanged row is not written. The same values as before.

## Offers move by declared moves; copies name their record (unreleased, not tested)

A supplier offer and a contractor's invoice offer declare their moves and who
makes them; any other is refused. Loops of `setattr` over records without a state
became `write_fields`.

## Bills ask their orders (unreleased, not tested)

- **Narrows:** a bill is asked for, approved and booked only on an approved, partly received, received or closed order; a bill waiting on another goes back with the reason. An advance on an order is paid only while the order is approved or partly received, for its supplier and currency; what a bank or provider reports as paid is still recorded (D-1688).
- What holds a purchase order's cancel is told to buying: bills waiting or booked, advances paid and not given back, contractors' papers (D-1689).
- Money checks list the booked bills and the advances left on an order that is not approved or is cancelled; nothing is changed (with D-1688).
- Two lists more: paid advances with something left whose supplier or currency is not their order's, and (to be read) those on a closed order.
- Approving a bill only looks at its order until the stock is held, so it takes the two in the same order as accepting goods (D-1706).


## No copy of what our own employees earn (unreleased, not tested)

- D-1733: the register of visits to bill makes no row for an own employee's
  visit; a row that stood for a contractor changes its standing only. Step
  `pa_0033_own_visit_copies` drops the salary rows, and the own-staff rows whose
  approval was taken back, that are not on a bill now and about which nobody
  said anything; the amounts stay on the visits.

## Banking is used by its front door (unreleased, not tested)

- What this module takes from Banking comes from `dotmac_banking` itself.

## When visit billing was switched comes from the history (unreleased, not tested)

- Read with `holds_since`, no longer from a stored row's day (D-1667).

## Two refusals that still ended as a reference number (unreleased, not tested)

D-1710: a settled historical invoice without its deferral position, and a goods
receipt that isn't accepted, are said to the person.

## Party is used by its front door (unreleased, not tested)

- What this module takes from Party (supplier and contact names, the openers' rights) comes from `dotmac_party` itself.
## Pay and bank details out of the history (unreleased, not tested)

- **Narrows:** the history keeps only THAT a supplier account's name and bank code changed, by whom and when.
  Older lines are hidden the same way when read; no migration (D-1482).

## Rights a page looks up (unreleased, not tested)

- D-1456: the pages that look for doubles or change a party look up the party's opening rights.
- D-1448: the new-supplier form looks up the rights its doubles check asks (not tested).

## A new supplier and contact on their own page (unreleased, not tested)

- D-1398: the new-supplier form takes a company already known or a new name with phone and e-mail, says the likely doubles, and saves both in one (not tested).

## The owner of a record ties it (unreleased, not tested)

- D-1402: whoever says what a supplier offer is may undo the match (not tested).
## The invoice share tables say who writes them (unreleased, not tested)

The two tables of contractor invoices read by another application say who writes, reads and sees them, and that no row is removed. Cancelling a contractor's invoice says it can't be undone.

## Another application is told no id it never had (unreleased, not tested)

- The lists of received answers and invoice offers no longer name the records of other applications as left out: their rows never move.
- The lists of contractors' work and invoices name, to an application a record was sent to before, that record's id only (step `pa_0032_contractor_former`).

## Status writes by declared steps (unreleased, not tested)

Contractor work declares its moves and the functions that write them; any other move is refused (not tested).

## A bill's price moves with the bill's right (unreleased, not tested)

D-1338: a bill or price credit at another price than ordered moves stock on the ground `payables.document`.

## A contractor hands in their invoice or asks an advance (unreleased, not tested)

Off until "Contractors hand in invoices and ask advances" is on and supplier money
leaves from another application. A person with "May bill" starts a draft from their
own order, adds files and hands it in; staff send it back with a reason or approve
it. An advance stays within "Most of an order paid ahead" (100%). Finance makes a
draft advance of one. Step pa_0031.

A paper the contractor has not handed in can't be approved; a press of "Hand in"
says why it can't go; a file they add is read by their whole firm and taken back
only by who added it; "Take back" can say why.
An advance counts what was already invoiced. An advance paid by finance and not
yet taken off a bill holds "Bring supplier money back here". A bill paid in part
is answered as such, and "Finance is gone" leaves its visits there (D-1480). If
finance comes back after that, only the note changes and the paying side holds
payment of what it was told is refused (D-1481).
A paper its sender refused is held on the paying side whatever stands there; a
visit paid in part is heard as a paid one; the rest of what was paid in part is
told to the paying side before it is billed here (D-1490).
The visits of a part-paid invoice say "ended" too, and what was paid on such a
line is not wiped by what the paying side says afterwards.

## A part-paid invoice is not refused when finance is gone (unreleased, not tested)

It keeps its number here and says what was paid there and what was not (D-1467).

## A refused invoice does not keep a gone finance (unreleased, not tested)

"Finance is gone" counts only invoices that are neither paid nor refused, so it
can't be pressed again for them.

## A file gone while their invoice was a draft is asked again (unreleased, not tested)

A newer approval forgets the files that were recorded as gone, so they are
fetched again.

## Oneself is counted by the press's own right (unreleased, not tested)

F4.

## The approval says that files go along (unreleased, not tested)

F3.

## A removed file does not hold the bill (unreleased, not tested)

F2: a file no longer on the record is passed over when the others move.

## Files leave only with an approval (unreleased, not tested)

F1: nothing is sent while the invoice is a draft again or cancelled.

## A restore where the work is (unreleased, not tested)

R9: another restore mark makes the sent invoice count as newer; an offer on a bill takes over the approval number so that the answer is heard.

## A press reads the offer under its lock (unreleased, not tested)

R8: two people at once, the second sees what the first did.

## Tax withheld on money paid ahead (unreleased, not tested)

R7: its share of an advance used is told as withheld, not as paid.

## The note and the reason follow the invoice (unreleased, not tested)

R6: what is no longer billed is said while it waits, with currency; the reason
for more than approved goes into the bill's explanation.

## Numbers that start again each year (unreleased, not tested)

R5: an invoice number is once a year where the supplier's terms say so.

## Money paid ahead is asked about for a received invoice (unreleased, not tested)

R4: also where the invoice names no visits.

## It is this bill looks at the visits (unreleased, not tested)

R3: where the invoice names visits, all of them stand on that bill.

## A paper is billed here or sent, never both (unreleased, not tested)

R2: New is offered only while supplier money leaves from another application;
approving refuses a paper that is on a bill here; a bill with the number of an
approved invoice that was not refused is refused.

## Invoices at finance hold the return of supplier money (unreleased, not tested)

R1: "Bring supplier money back here" waits for invoices approved and not booked
there, also those without visits; a gone finance application refuses them.

## A contractor's own invoice between two applications (unreleased, not tested)

Migration `pa_0030`: the invoice and its visits where the work is, the offer
where it is paid, and the two lists' tables (D-1363).
Entered, approved and published (with its files) where the work is; received,
put on a bill by a person and answered with amounts where it is paid. Both
flows start off.

## A paid visit is told as paid (unreleased, not tested)

Where a contractor's own invoice takes the place of our paid sheet, what was
paid on the sheet counts for the new bill (D-1394).

## Old drafts are listed (unreleased, not tested)

- A typed supplier bill left in draft past a setting's days (180) is listed by the money
  checks, with who can solve it.

## Payables' refusals are said (unreleased, not tested)

D-1356: `Refused`, `RefusedConflict` and `RefusedAmount` carry the sentences a
person reads, on bills, credits, payments, advances, refunds and price credits;
before, they ended as "something failed". A bare own class is a fault for the
log. Three payment sentences lose the code in brackets; `.code` keeps it.

D-1427: a bill with tax and no tax code, and a payment that can't be taken back
because a credit settled its VAT, say why instead of "something failed".

## Held supplier VAT: one order of locks (unreleased, not tested)

An advance taken off a bill or put back, and a bill or a credit taken back, hold
the tax periods before their first booking; a cancellation locks what is owed
before the bill (D-1315).

A credit that split held VAT may be refunded and the refund reversed; a credit
whose use released VAT says: book a bill of the same amount (D-1316).

A bill brought over with held VAT and no tax code is refused when it is taken
in (D-1317).

## Unreleased

- A supplier credit that split held VAT can be taken back; the register counts its VAT again and the payment can then come back (D-1291; not run).
- Held VAT on a line without a tax code is refused at booking and release; it goes to an asset or liability account only (D-1292; not run).
- A company holding VAT takes the tax periods before a save's first booking (D-1290; not run).
- VAT held until a bill is paid: a person sets up the holding account ("Hold this tax until the bill is paid"); each payment, advance and credit set against the bill puts its share in the tax register in the same save, a payment taken back and a credit note over claimed VAT lower it (D-1107; not run).

- The two visit flows are links to the integrator and no visit file imports it: without the link nothing is matched or offered, a line received earlier is held as after a restore, and the variants add no dependency (join repairs; not tested).

- Suppliers from a file are refused while a needed own field of Supplier exists (D-1201, not tested).
- Suppliers from a file: a currency that isn't three letters is refused at its row (D-1200, not tested).
- Suppliers load from a file with their company, made once (dotmac-imports is a
  dependency now; not tested).

- A visit in the register holds its installer only while no company is said for
  it; an installer with only settled visits may be merged and retired (D-1306,
  not tested).
- Two credit notes of one supplier with one number in one save are refused (D-1150, not tested).
- A visit finance paid whose approval went can be left approved, and our own bill of a visit approved anew after finance paid it is not paid either (D-1266, D-1267; off; not tested).
- A visit finance says it paid after it ended here is billed there, and our own bill of it is not paid; "Leave it billed there" lets a payment held by an ended visit go; "Finance is gone" is not pressed again over a paid line; the job asks back nothing finance paid and "Leave it approved" needs the amount still approved; a restored database without a mark asks for the bank comparison (D-1214 to D-1218; off; not tested).
- A released visit's press is listed as "Released, being finished", and as "Not finished" with the reason once the tries are used up (D-1199; pa_0029 changed before joining; not tested).
- "Finance is gone" leaves what was said paid and shows how many; an ended visit still on a booked bill holds its payment; a line whose approval no longer stands is asked back; a restore not yet confirmed asks for the bank comparison, and lines are ticked while a sender's restore waits; a large number of tries waits a day at most (D-1155 to D-1157, D-1190; pa_0029 changed before joining; not tested).
- "It was not this bill" is offered again; a visit goes on no line of goods the store keeps (D-1148, D-1149). Money's lists for supplier money, received and unknown visits each have a page of their own (their kinds are renamed; they shared the list of the kind they read under) (not tested).
- A press kept while the finance application had a visit is finished by the work orders job; what it needs on the line: tries, next try, why not (pa_0029, not tested). "Asked back" starts both waiting sentences.
- Contractors paid by another application, the finance side and the answers
  (pa_0028, off, not tested): received lines wait to be billed and are never
  booked or approved by themselves; the match is asked again up to payment;
  answers (taken, on a bill, booked, paid, released, refused with why) are
  published as `contractor_answers`; after a restore, paying waits for a person
  who compared with the bank. The sending side reads the answers, so the switch
  can be put on; a released visit is listed to be pressed again.
- Before money could move twice (D-1093 to D-1098, not tested): a press and the
  job can't pass each other and a line finance has is not overwritten; a visit
  on a bill is not sent and one that is away is not booked here; "Leave it
  there" and "Finance is gone"; "only when ticked" stays over a release; one
  asked-back press is kept; what is away is not "waiting".
- Contractors paid by another application, the sending side (pa_0027, not
  tested): a switch "Supplier money leaves from", a line written in the save that
  approves a visit, published as `contractor_work`; asked back and released only
  by their answer. Off; it can't be put on until answers are received.
- Visits: whoever books says which bill line is a project's visit; nothing is reckoned from amounts; what is left of an earlier bill is asked about whatever the tolerance; a visit said to be paid says "It was not this bill" first; credit note numbers start again with the bills' (D-1089 to D-1092, not tested).
- Visits between two apps, repaired (not tested): taking a visit's approval back
  holds the bill (D-1041); "It is this booked bill" counts credits, asks the
  approval again, keeps who and why, and "It was not this bill" takes it back
  (D-1044, pa_0025); a bill not taken up by its visits is still asked about
  (D-1045); a project has a visit's cost once (D-1046); per supplier, numbers
  may start again each year, off at the start (D-1047, pa_0026).

- Suppliers load from a file with their company, made once (dotmac-imports is a
  dependency now; not tested).
- A supplier's number is held by one bill from the moment it is saved: draft,
  waiting, booked or imported (change 9; not tested).
- A visit row written by two at once is read again by itself (not tested).
- A received visit's company is the source's word, also when nobody; booking and
  drafting compare it (V2; not tested).
- A visit from another application has no installer and names it (V5; pa_0024;
  not tested).
- Every draft that carries visits is asked about earlier bills, counted from when
  the approval was known here; "It is this booked bill" (V1; pa_0023; not tested).
- A visit comes off a bill only from our own sheet nobody has changed; a draft
  checks its visits again under the lock; book, ask, payment approval and "Paid
  by hand" are only a person's, the bank's report keeps its road (not tested).
- A credit's Book and use, an advance's pay and use, and a refund's record are a
  person's too (not tested).
- The summary of the supplier list names the suppliers matched to the application
  that asks, so its comparison doesn't say "Differs" for them (not tested).
- A matched supplier is left out of the list only for the application it was matched to. (not tested)
- A return's credit and price differences clear the delivery's "received, not yet billed" account; a bill over deliveries on two accounts moves each its share (D-899); a booked bill's line accounts are not re-worked out (not tested).
- Suppliers open their company (name, contacts, identity with its own right); a supplier is never merged away. A supplier another application sent shows the likely ones first, and a wrong match can be undone (not tested).
- Suppliers between applications (pa_0018, not tested): a list another
  application may read (name, e-mail, phone; never bank details), and what was
  received waits until a person accepts it.
- A bill whose tax waits for payment can be closed by an advance: taking it off releases its share of the deferred tax, putting it back takes it back; it comes off by itself at approval again (pa_0020; not tested).
- Says how its records end and how its steps are undone, for the register (not
  tested).
- Says which ledger accounts it names, so accounting doesn't move or retire one in use (not tested).
- A supplier's refund is left out of what an advance can still pay; two credit
  lines on one bill line are taken out of the tax register once (not tested).
- Refunds from suppliers (pa_0017): money back on a credit's unused amount or on an advance, recorded and reversed; a new right to reverse one.
- The tax register's page shows the deferred tax of bills that no return holds, released by a payment or not, line by line.
- A taxed credit against a registered bill is booked: each taxed line names the bill line it lowers, the register takes out its deductible share and that figure leaves the tax account, the rest comes off the cost. Reversing the credit counts it again.
- Says how its records end and how its steps are undone, for the register (not
  tested).
- What the tax register would refuse is said in words, already when the bill is handed in. A bill in another currency is registered at its own rate.
- The daily tax check expects only the deductible part. Tax that is not wholly deductible is refused on goods and asset lines until it can be put in their cost. A taxed credit that names no bill is refused.
- The deductible tax of a booked supplier bill goes in the tax register; the rest is cost. A taxed line says its tax code or that its tax is not deductible; the bill shows each line's standing, deferred tax among them. A taxed credit against such a bill is refused until the register can take back a part. pa_0016.
- A foreign bill paid at another rate books the difference to currency gain
  and loss (not tested).
- A bill or credit in another currency with no rate is refused (not tested).
- Answers purchasing's "received but not billed" where it is installed
  (not tested).
- Every booking of bills, credits, credit uses and bank-file lines runs inside its
  command; a stock price difference is drafted first and named with first=.
- A vote on a bill whose order price changed since it was handed in sends it
  back with the new price. pa_0015.
- Staff add files on the record's page (bills; orders, receipts and returns).
- Blocks for the finance dashboard, each shown to who may open its list
  (not tested).
- Bills, credits, payments and their reversals book in their step (`then`).
- An asset no longer held or written off in full is said as such when a price
  can't be undone (AssetMaker.gone).
- A bill sent back in approvals is a draft again ("Send back"), and can be asked
  again; a rejected one is cancelled.
- A credit against a bill takes the bill's rate; another rate is refused.
- The rights for a bill without an order, and for the stock and assets a bill
  moves, are asked of whoever hands it in, not of the voter.
- void_return_credits(ctx, return_number=, right=) returns the cancel commands
  instead of writing the status itself.
- Reversing a credit puts its uses back inside the step.
- The last asset piece of a bill line takes the rounding in company money.
- A voter on a bill above the receipt needs none of payables' own rights for the
  step: the finished approval is the ground.
- A foreign bill's price difference goes to stock or assets at the delivery's
  rate, the rate difference to exchange difference.
- A price is undone the way it was booked, or not at all; a drafted return credit
  counts as gone already.
- A typed price credit names the bill line it lowers; stock and assets follow it.
- All credits of one return are never for more than went back.
- Booking or reversing says in words which right is missing, before anything is booked.
- Month end lists what is still open here; warn or block is a setting.
- A bill with assets can be reversed while they were never used; another price on
  an asset in use follows the category's setting.
- A bill priced otherwise than its order leaves nothing on "received, not billed":
  the difference goes to the stock still there, to the price difference account,
  or to the asset (its expense account where in use). A bill that came first
  prices the delivery.
- A vendor's person who may bill sees their own bills in the portal, with the
  amount and whether each is paid. Read only.
- A bill is made from a purchase order or a goods receipt with what is not yet
  billed; order lines, deliveries and orders are picked.
- "Pay these" puts chosen bills on payment drafts; approving stays its own step.
- The supplier can be sent a payment's details (setting, off).
- A reversed credit no longer cancels its bill, its reversal is on the
  supplier's account, credits never pass the bill, and a credit is used only on
  the same account and rate. Booking says who submitted.
- The server sets the account of goods and asset lines; the billed pieces are
  kept on the bill line; a piece's rounding goes to the last one. Buying assets
  on a bill is a setting, off.
- A line may say its goods become assets in a category: one asset for each
  piece, made on delivery (or on a bill without an order) by the assets module.
- A booked supplier credit is set against further bills, and it is reversed whole, or one later use is taken back by itself. A return to the supplier drafts such a credit.
- A supplier's credit note is typed in and booked: against its bill as far as still owed, the rest unused credit (`pa_0010`).
- Ready-made reports: purchases by month and supplier; purchase, credit note and payment day books.
- A bill line may name a vehicle; booked lines are offered to assets for its costs.
- A supplier bill line can name a project; booked lines without a goods receipt
  are that project's supplier cost. (not tested)
- A supplier record: days to pay, usual currency, tax and accounts; a new bill
  takes its due date and accounts from it when left empty. Balance and overdue on
  the supplier, ageing and statement reports, supplier bills and payments on the
  party page. (not tested)

## 0.2.0a1 — unreleased, not tested

- A supplier payment is recorded or cancelled only by its command, which asks
  banking first: `record_supplier_payment` and `cancel_supplier_payment` are no
  longer public.
- Supplier bills are typed on a page and booked in one save (step pa_0008), with
  advances, their use against bills, and supplier bank accounts (sealed number).
- A bill meets its order and receipt (`bind_orders`); tolerances and what happens
  above the ceiling are settings.
- D-69: a credit, a settlement or an advance can't take what a prepared payment
  waits to settle. D-155: an advance on an order comes off its bill at booking.
- One supplier number once, however it is spaced or cased.
- The supplier's account is fixed on a payment at approval; a changed account
  stops it. Approved payments go to the bank file (`banking.payment_sources`).
- Withholding is asked of tax (`withholding.withholdings_for`).
- A bill above what was received waits for approval (`dotmac-approvals`); one
  person may give it unless the organisation says otherwise.
- A reversed bill frees its supplier number for the corrected one.
- A supplier payment is typed on a page: approve (tax withheld), paid by hand
  (claimed at banking) or in a bank file, reverse.
- A return of billed goods drafts the supplier's credit note.
- `require_bound()` refuses a start without the order facts.
- Needs approvals, banking, party and tax.

## 0.1.0a7 — unreleased

Publication happens only through the release lane after review and Michael's separate
release go. No assembly adopts this candidate by this change. Billing is untouched.

D-9 (Michael, 2026-11-17/18: two-person approval is never compulsory; separation of
duties is an optional per-tenant policy, default off).

- `separation_of_duties: bool = False` (keyword-only) on `create_supplier_payment`,
  `approve_supplier_payment`, `record_supplier_payment` and
  `reverse_supplier_payment`. The default is OFF per Michael's no-compulsory-two-person
  ruling: a caller that does not name it gets no separation, so one operator can run
  the flow. A caller that wants two-person approval passes `True`; an assembly passes
  its tenant policy explicitly. The `separation_enforced` column default stays `true`
  so existing rows remain strict; new rows take whatever the service passes.
- `create_supplier_payment` stamps the policy in force on the row
  (`supplier_payments.separation_enforced`, NOT NULL, default true). Approve, record
  and reverse enforce the separation when `row.separation_enforced or
  separation_of_duties` (the stricter value wins). The flag is part of each command's
  idempotency fingerprint; a replay of `create_supplier_payment` for an existing
  number under a different policy is a `Conflict`.
- Migration `pa_0007_separation_policy`: adds the column, rewrites
  `ck_supplier_payments_sod` as `NOT separation_enforced OR (<a6 predicate>)`, and adds
  the `supplier_payments_guard_policy` UPDATE trigger that refuses any change of the
  stamp. Downgrade refuses while any row has `separation_enforced = false`.
- WIDENING, stated plainly: the owner's separation-of-duties rule and the
  database CHECK `ck_supplier_payments_sod` are relaxed PER ROW when that row's stamp
  is false. Rows stamped true (every pre-a7 row, and every row prepared with an
  explicit `True`) are enforced exactly as in a6, in the service and in the database.
- Forbidden and not done: no synthetic distinct actor strings; the audit trail names
  the one real actor.
- DISCLOSURE (explicit widening under section 8b): with the tenant policy ON, the
  database backstop is only as strong as the INSERT stamp. The database cannot see the
  tenant policy, so any `app_user`-level writer (or a buggy assembly path) can insert a
  DRAFT stamped `separation_enforced = false` and take it through single-handed. The
  a6 unconditional CHECK prevented that. The assembly (ERP) is responsible for passing
  the policy explicitly, reading back `separation_enforced` after create and refusing a
  mismatch; that control is not built here.
- `separation_of_duties` must be a real `bool`: any other value (None, 0, "") raises
  `TypeError` before anything is written, so a falsy non-bool can never relax a row.
- The flag joins an idempotency fingerprint only when it is `False`, so enforced
  (`True`) calls keep their a6 fingerprint bytes, replays and the reversal event's
  fingerprint.
- `pa_0007` downgrade takes `LOCK TABLE ... IN SHARE ROW EXCLUSIVE MODE` before it
  checks for relaxed rows.

## 0.1.0a6 — unreleased

Publication is authorized by Michael (register v1516, D-9 and the a6 VAT-release and
WHT work) but happens only through the release lane after review. No assembly adopts
this candidate by this change. Billing is untouched. No second person is required by
any new command (Michael, 2026-11-17: maker-checker is optional and off).

- Cash-basis release of deferred input tax at payment. `declare_tax_deferral` declares,
  as an immutable owner fact (one row per tenant and deferral account, never metadata),
  that tax booked to a deferral account is released to a release account as the
  invoice is paid. `record_supplier_payment` now freezes one
  `supplier_payment_tax_releases` row per (invoice, deferral account): the proportional
  share of what remains deferred, rounded half up to the policy's minor units, and the
  exact remainder on the final payment (`deferred_tax_release`,
  `invoice_deferred_tax_position`). The payment consequence appends Dr release / Cr
  deferral per row to the a5 lines; the reversal mirrors them. A payment with no rows
  is byte-identical to a5 (fingerprints pinned). A credit note carrying deferral tax
  must name its invoice and cannot exceed what remains deferred
  (`deferred_tax_credit_requires_invoice`, `deferred_tax_credit_exceeds_remaining`).
  A negative position is a data fault and is refused (`deferred_tax_position_negative`).
- `admit_historical_tax_deferral`: verifier-bound, no GL. Records the deferral already
  released before admission on a settled historical invoice, so its first payment here
  cannot over-release. Without it, such a payment is refused
  (`historical_deferral_unproven`). Basis-neutral: `released_before_admission`, and
  opaque `releases` evidence whose meaning the verifier defines. Domain
  `payables.historical-tax-deferral.v1`.
- Withholding at payment: a withholding account that is the payment's cash account, an
  allocated invoice's liability account or a declared deferral or release account is
  refused at creation and re-checked at approval and recording
  (`withholding_account_conflict`). The consequence shape is unchanged.
- `admit_historical_supplier_credit` (R5b): verifier-bound, no GL. Admits a settled
  historical invoice that was overpaid as an APPROVED credit note (no lines, no tax),
  an immutable `historical_credit_receipts` row with its settlements, and a
  `historical_credit_recognized` liability event of minus the credit. Refused unless the
  settlements exceed the total by exactly the credit (`historical_credit_not_overpaid`)
  and the carried supplier control amount equals minus the credit
  (`legacy_gl_does_not_hold_credit`). Such a credit has no accounting consequence or
  receipt (`historical_credit_has_no_consequence`), and its invoice cannot be recognized,
  admitted or posted. `apply_credit_note` applies it unchanged. Domain
  `payables.historical-supplier-credit.v1`.
- Invoice and credit-note consequences skip a zero-value line's amount entry (a tax-only
  line keeps its tax entry) and refuse an empty, unbalanced or zero-valued entry set
  (`consequence_entry_invalid`). Stored lines are unchanged; fingerprints are unchanged
  for every document without a zero line.
- `PayablesError` accepts an optional keyword `code`; every new refusal sets it and
  carries it in parentheses in the message. Existing raises are unchanged.
- Add `pa_0006_tax_release_hist_credit` (additive: `tax_deferral_policies`,
  `supplier_payment_tax_releases`, `credit_note_tax_splits`,
  `credit_application_tax_releases`, `historical_tax_deferrals`,
  `historical_credit_receipts`, `historical_credit_settlements`; forced RLS,
  append-only triggers, SELECT and INSERT grants only). No released table or column
  changes. Its downgrade refuses once any row exists. The revision id is shortened
  from the design's `pa_0006_tax_release_history_credit`, which exceeds the 32-character
  `alembic_version.version_num`.
- Credit notes against paid invoices and credit applications (spec rev 3, section 11).
  Credit kind is structural: a CASH credit is a historical overpayment
  (`historical_credit_receipts`); every other credit is a DOCUMENT credit. At approval
  a credit's tax on a deferral account is split, frozen in `credit_note_tax_splits`:
  min(tax, still deferred) reverses the deferral account and the rest reverses the
  release account (the share already claimed); the credit consequence emits both
  (a credit whose split puts nothing on the release account is byte-identical to a5).
  Refused: tax above the invoice's net tax (`credit_tax_exceeds_invoice_tax`), a line
  taxed to a release account (`credit_tax_on_release_account`). Applications release
  deferred tax into `credit_application_tax_releases`: a CASH credit like a payment
  (proportional, exact remainder at final settlement); an own DOCUMENT credit only at the
  final settlement, which releases exactly the remainder; a DOCUMENT credit set off against
  another invoice that still defers tax is refused (`credit_setoff_on_deferred_invoice`).
  `build_credit_application_accounting_consequence` (Dr release / Cr deferral) and receipt
  kind `supplier_credit_application`; none when nothing was released
  (`credit_application_has_no_consequence`). Reversing a payment after a credit settled the
  invoice's VAT is refused (`payment_reversal_blocked_by_credit_vat`); reverse the credit
  first. Owner invariants at every write: R >= 0, Claimed >= 0, credit tax <= D
  (`deferred_tax_position_negative`). No un-apply. `deferred_tax_credit_exceeds_remaining`
  is removed.
- An external settlement observation takes the invoice lock and is refused while the
  invoice still defers tax (`settlement_observation_on_deferred_invoice`), because it
  lowers the balance without releasing; payments are unaffected. The payment owner string is reserved: the public `record_settlement` refuses it (`settlement_owner_reserved`) and `record_supplier_payment` uses a private path. A credit application
  validates its amount before any release is measured.
- Review hardening: a historical-credit replay with another credit number, evidence
  reference or admitting actor is a conflict; credit approval refuses deferral tax on
  unproven settled history (`historical_deferral_unproven`); `apply_credit_note` and
  `reverse_supplier_payment` take the invoice lock (payment, obligations, invoices in
  id order); both historical admission paths queue on a PostgreSQL advisory lock keyed
  by (tenant, legacy settlement id).
- Kernel floor unchanged at a103.

## 0.1.0a5 — unreleased

Publication is authorized by Michael (register v1302 rulings; W9) but happens only
through the release lane after review. No assembly adopts this candidate by this
change. Billing is untouched.

- Governed reversal of a RECORDED supplier payment (`reverse_supplier_payment`):
  RECORDED -> REVERSED, terminal. A reason and reversal date are required; the
  reverser must differ from the payment's recorder and approver; the payment's own
  accounting receipt must exist (`payment_not_in_ledger`). Every allocation is
  returned to its obligation's outstanding balance (status recomputed, never above
  face) and a positive `settlement_reversed` liability event is appended; existing
  settlement observations are never edited. `build_payment_reversal_accounting_consequence`
  exposes the balanced GL reversal (Dr cash net, Dr each withholding account, Cr
  liability); `record_accounting_receipt` accepts `supplier_payment_reversal`. The
  original payment consequence stays rebuildable after reversal. Idempotent.
- Settled historical admission (`admit_historical_settled_invoice`): the
  verifier-bound admission of a POSTED STANDARD invoice with legacy settlements.
  The obligation is created at full face; each settlement becomes an immutable
  `historical_settlements` row (amount, date, legacy payment reference, withholding
  counted as settled) and a negative liability event; the outstanding balance is the
  residual proved exactly from the settlements. No accounting consequence (legacy AP
  control already holds the residual). Refused: FX or currency mismatch
  (`fx_difference_unsupported`), over-settlement, totals or residual not proved by
  the settlements, duplicate legacy settlement ids, settlements before the invoice
  or after admission, prepayment, no settlements, and a fully settled invoice (no
  open obligation). Uses the same receipt table, so the ledger guard and the
  supplier-payment lifecycle treat the residual like any admitted historical
  liability. The unpaid admission is unchanged and shares one implementation.
- Settled admission ledger binding: every `HistoricalSettlement` and
  `historical_settlements` row carries the legacy payment journal reference and the
  imported destination journal reference (both required). ERP verifier contract: read
  the restored flip-window legacy snapshot read-only; a settlement is one legacy
  payment allocation on a payment whose status is posted, whose journal is POSTED in
  the legacy GL and whose imported journal exists; `source_row_fingerprint` is the
  sha256 of the canonical legacy allocation row; the residual is cross-checked
  against the legacy GL control-account lines for that invoice. A legacy settlement
  id is unique per tenant across all admissions (one allocation settles one invoice).
  Money is exact two-decimal (correct for NGN); other minor-unit currencies are
  refused until the contract is widened.
- Reversal ceiling: a reversal may not reopen more than the obligation's face less
  its historical settlements and credit applications.
- Recognition of an imported APPROVED invoice (`recognize_approved_invoice`): writes
  the `invoice_recognized` liability event and the obligations from the invoice's own
  schedule exactly as `approve_invoice` would, with no status regression and no edit
  to imported evidence. Allowed only for an APPROVED invoice with no recognition
  event, obligation, accounting receipt or historical receipt. The evidence
  reference, actor and approval reference are kept in the permanent
  `invoice_recognitions` row, guarded by a database trigger; the assembly binds the
  reference to its reviewed list and enforces who may act. A trusted verifier
  (`ApprovedInvoiceRecognitionVerifier`, same savepoint-contained read-only model as
  admission) must prove from snapshot evidence that the legacy invoice was APPROVED
  and never POSTED (no legacy journal entry, posting date or GL lines); the evidence
  and its fingerprint are recorded on the permanent row, and the call is refused
  without it. Idempotent; other evidence for an already recognized invoice conflicts.
- Add `pa_0005_reversal_settled_history`: nullable reversal columns on
  `supplier_payments`; the status, evidence and separation-of-duties CHECKs and the
  lifecycle trigger are replaced by supersets of the pa_0004 ones (RECORDED ->
  REVERSED only; approval and recording evidence immutable); new tables
  `invoice_recognitions` and `historical_settlements` with forced RLS and
  append-only triggers. No released data is rewritten. Downgrade refuses once a
  reversed payment, recognition or historical settlement exists.
- Kernel floor unchanged at a103.

## 0.1.0a4 — 2026-11-15

Published and tagged as `dotmac-payables-v0.1.0a4` (release run 43678443005).

- Add the supplier-payment lifecycle as governed commands:
  `create_supplier_payment`, `approve_supplier_payment`,
  `record_supplier_payment`, `cancel_supplier_payment`. State machine
  DRAFT -> APPROVED -> RECORDED, or CANCELLED from DRAFT/APPROVED. The approver
  must differ from the preparer; the recorder must differ from both. Every command
  is idempotent through the kernel `execute_once` and tenant scoped.
- Allocate a payment to open obligations of one supplier and currency; the sum
  committed to DRAFT/APPROVED payments can never exceed the outstanding balance.
  Recording settles each allocation through `record_settlement` in the caller's
  transaction (all or nothing) and refuses a reused bank reference.
- Create, approve and record refuse an allocation whose invoice has neither an
  accounting receipt nor a historical receipt (`liability_not_in_ledger`: paying
  it would debit a control account that was never credited), and whose invoice
  exchange rate differs from the payment's (`fx_difference_unsupported`: realised
  FX is not modelled in this release). Amounts with more than six decimal places
  are refused rather than rounded. Record locks obligations in obligation-id order.
- Optional withholding-tax lines reduce the cash credited, not the liability
  discharged.
- `build_payment_accounting_consequence` exposes the balanced, provider-neutral
  GL consequence of a RECORDED payment: Dr supplier liability account(s) for the
  gross, Cr the cash account for the net, Cr each withholding-tax account.
  `record_accounting_receipt` accepts document kind `supplier_payment`. Payables
  writes no GL, moves no money and calls no provider; RECORDED is an assertion
  that money left through an external channel.
- Add `pa_0004_supplier_payments` (additive: `supplier_payments`,
  `supplier_payment_allocations`, `supplier_payment_withholdings`, forced RLS,
  lifecycle/append-only triggers, evidence and separation-of-duties CHECKs). No
  released table or column changes. Its downgrade refuses once any supplier
  payment exists (forward correction only), as `pa_0003` does for receipts.
- Kernel floor unchanged at a103; no new kernel API.

## 0.1.0a3 — 2026-11-12

Published and tagged as `dotmac-payables-v0.1.0a3`.

- Add narrowly verified historical POSTED, wholly unpaid STANDARD invoice
  admission. Preserve original nullable actors and posting time, record a
  permanent immutable receipt, and recognize the full original obligation
  without approving again or producing duplicate imported GL consequences.
- Require kernel a103 for versioned cv1 semantic evidence fingerprints.
- Historical admission refuses a `scoped_session`; callers must pass a plain `Session`.

## 0.1.0a2 — 2026-11-10

Published, tagged as `dotmac-payables-v0.1.0a2` from exact protected-main
revision `a9b777d6` by release run `42883090361`.

- Historical or imported supplier invoices and credit notes whose
  supplier-issued document number was never captured may persist that absence
  as NULL. New documents created through the service contracts still require
  the supplier document number; internal document numbers remain required.
- Adds `pa_0002_optional_supplier_doc`, which makes both persisted
  `supplier_document_number` columns nullable.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32479337788`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Product-first supplier-liability owner extracted from ERP behavior.
- Invoice, credit, obligation, credit-application, settlement-observation and
  accounting-consequence/receipt contracts.
- Independent `pa` migration lineage in `mod_payables` with forced RLS.
