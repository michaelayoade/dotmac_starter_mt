# Changelog — dotmac-billing

## A payout or a provider loss taken back while the books are away (unreleased, not tested)

- D-2505: one taken back before it was in any total or book is given to books that
  begin here with both its entries, and to nobody else.
- One these books had booked, and that was taken back while Accounting was off, is
  reversed by "Book what was kept"; its entry stood for ever. One reversed at once
  is on no list any more.
- What waits says the bank's own ledger account where the payout named it.

## A kept booking says when it was entered (unreleased, not tested)

- D-2506: postings, payouts, losses at a provider and namings of a bank, for books
  that begin later.

## Five steps take the tables that are there (unreleased, not run)

- D-2588: bi_0028, bi_0029, bi_0030, bi_0032 and bi_0033 changed tables of a plane
  the application may not have. Corrected in place: never released.

## An invoice beside ticketing without its pages (unreleased, not tested)

- D-2498: the ticket of a credit note may be of a kind that only some compositions of
  ticketing declare; the start refused the two together.

## A transfer form sent again with other answers (unreleased, not tested)

- The customer reads what to do, not the name of an internal key.

## A payment file's amount is never rounded (unreleased, not tested)

- D-2480: an amount with more decimals than its currency has is refused in the
  preview, and again when the row is loaded. It was rounded.

## The control figure's hand-over day for VAT is published (unreleased, not tested)

- D-2477: with Tax, a control figure's checksum covered the day VAT is handed
  over while the list left it out, so the books refused every one. Both now
  come from one list of words, and a figure with another word isn't made.

## A postpaid customer can be invoiced (unreleased, not tested)

- D-2445: a charge of a postpaid customer always says "arrears", whether it is
  invoiced at the start or the end of the period; before, issuing any such
  invoice was refused. `collection_timing_of(terms)` is the one place that says
  it. Prepaid is unchanged. A stored word that is neither is refused in words.

## The posting definitions are a package of their own (unreleased, not tested)

- D-2253: `posting_catalogue` moved to `dotmac_posting_contracts.billing`; no
  copy and no second name. `ASSET_SALE_ACCOUNT_POINT` is in `asset_sales`. The
  daily total's words are the contract's.

## A reference stays used, and no name is kept (unreleased, not tested)

- **Narrowing:** money paid back keeps its reference. Free again only where the
  payment never came in: reversed as entered wrongly, or bounced with nothing of
  it gone back any other way.
- A payments file's stored refusal names amount and day, no customer; "Reference
  already used" before saving names the account only with
  `billing.account.read`.

## Two customers, one reference, at once (unreleased, not tested)

- The second of two typed at the same moment for two customers is told of the
  first, not "This is not possible now". Nothing was booked twice before either.

## Who sees: two staff pages added (unreleased, not tested)

- D-2380: the pay-to details also say `billing.invoice_payment`, and the tax of
  an amount `billing.invoice_draft`. Words only; no right changes.

## A chosen account without Banking says what to do (unreleased, not tested)

- D-2326: issuing is refused with words pointing to "Set bank details". A typed
  account name has no road without Banking any more.

## "Online" only where a payment can be made (unreleased, not tested)

- D-2329: **Changed:** Payments being loaded is not enough. Without a usable
  connection, or with paying online switched off, a postpaid invoice with no way
  to pay is refused and a prepaid one says the balance.
- `bind_pay_link` takes a third answer, `can_pay`.

## One road changes where customers pay (unreleased, not tested)

- **Changed:** the form makes a way to pay with its currency only and nothing
  changes it. A named account (also the first), typed details and cash each need
  `billing.invoice_bank_details.change`, a reason and the answer shown; every
  change is in the history and told to everybody holding that right.
- New action `choose_account`; left empty, no account is named.

## The papers extra without Imports (unreleased, not tested)

- The `papers` extra no longer installs `dotmac-imports`; a payments file needs
  `billing_imports`.

## A credit note is mailed only where sending is on (unreleased, not tested)

- **Narrowing:** the Credit button makes the note's PDF, and mails it only with
  `send_invoice_when_issued` on. A person can still send it.

## VAT switched off (unreleased, not tested)

- D-2325: switching Tax on in Modules puts "The company charges VAT" back to on.
- D-2327: without a tax module no printed line says "with VAT".

## One bank reference, typed and imported (unreleased, not tested)

- **Narrowing:** a payment typed or loaded from a file whose reference stands on
  another of the two in the same bank account is refused and that one named,
  also with another amount or customer; a reason under "it is another payment"
  lets it through. Spaces and capitals make no other reference.

## Typed bank details can be saved (unreleased, not tested)

- D-2332: the command confirms the answer it showed, after its row lock.

## Who sees the accounts and the tax is said (unreleased, not tested)

- `billing.payment_accounts` and `billing.tax` say who sees; `works_with` names money_flows. Words only; no right changes.

## Invoicing is billing's (29 December, not tested)

- Invoices, ways to pay, series, the VAT switch and "What invoices print" move
  here from Money Flows (bi_0053; points are `billing.*`; the right is
  `billing.invoice_setup.*`). Tax is the link billing+tax; the payment file is
  the link billing+imports.
- **Changed:** with no Tax and the VAT switch not answered an invoice is
  refused, also for an exempt line, in words naming the setting. Without Tax an
  invoice is refused until the company's country is set.
- **Changed:** a way to pay with no account says "online" only where Payments
  runs; else a prepaid invoice says the balance and a postpaid one is refused.
- **New, widening:** where Banking does not run, a way to pay takes typed bank
  details or cash (`set_bank_details`, `pay_in_cash`; right
  `billing.invoice_bank_details.change`). Every change is recorded and told.

## Provider money head 2, the one list (29 December, not tested)

- `billing.refund.reverse` also undoes and records again the other returns of
  the payment that owe or lost something, in one save. **Widening:** it asks
  `billing.payout.unbook` where a loss is taken back and `billing.payout.book`
  where one is booked again. `ON_WORKED_AGAIN` and `ON_RESTORED` say so.
- A bounce is refused over a pay-back the bank has returned on which money was
  taken (D-2210). The day book leaves out credit only asked back (D-2211).
- One loss for one movement, both ways (`GiveMoneyBack.movement_id`), in the
  one list; company currency only (D-2206).
- Money taken out of a payment that is set aside for more than one thing is
  refused (`set_aside_for_two`): no road sets one payment aside for two, and the
  table that divided it is out of bi_0052 again (D-2224).
- The day book has a loss booked by its own command, and its taking back, each
  on its own day; a return's loss stays counted once (D-2217).
- A loss in another currency is refused in words that say what to do, in the
  bounce preview already (D-2225).
- The bounce preview names the requests that stop and is bound to them.
- A return's commands write its loss through `told`, so the kernel's guard takes
  it (D-2220); "payment bounced" goes off a request when nothing is owed or lost
  any more, though returns stand (D-2222).

## Money taken back after it was paid back (28 December, not tested)

- What was sent back or is with the bank is never undone, whether a payment
  bounced whole or in part or a provider took money. An unsent request stops
  only where the unused money is not enough.
- Above the customer's part: our loss for a prepaid customer (the new tick
  `our_loss`, else refused), the customer's debt on "to be paid back" for one
  who pays after use (or our loss, ticked); more than the payment held is
  always a loss by the tick. No VAT, no invoice. Booked by the return's own
  command (roles `provider_loss`, `to_be_paid_back`).
- **Widening:** a bounce or a return given by a person may book a loss; it asks
  `billing.payout.book` as well. **Narrowing:** a pay-back that was taken back
  too can't be cancelled.
- `given_back_of`, `return_failed` (no button yet). The bounce preview is sealed
  with the entries it lists. The bounce's "another one" box counted as ticked
  also when empty: cured.
- Step bi_0052 also adds `pay_back_postings.return_group_id`.

## A provider's returns, cured (28 December, not tested)

- A loss taken back asks its day and is refused to the same press afterwards; both loss commands say their lock.
- `billing.payment.give_back` is for a person only and refuses money that did not come in (that is `billing.payment.bounce`).
- An order is told what its set-aside money and invoices lost, one sum shared over its targets (D-2149, D-2158).
- `ON_PUT_BACK` says which entry is undone, once, and no amounts (D-2148).

## Money a provider gave back, in the books (unreleased, not tested)

- MF02, MF03 (part of job P; no button yet). `payment.give_back` and
  `payment.bounce` take `already_gone` and `beside`; `gone_back` lists what was
  taken back of a payment. A bounce hangs on its entry, so a reversed one no
  longer counts. A payout holds `brought_back`. New record: our own loss at a
  provider (`billing.provider_loss.book` / `.take_back`, under the payout's
  rights, by a person). Step bi_0052; role `provider_loss`.
- **Narrowings:** "Payment bounced" is refused while an earlier entry took money
  of the payment back and the person has not said it is another one; the refund
  of a part is not reversed by itself.

## An account given is taken back again (unreleased, not run)

- D-2239: `take_back_customer` and `show_from_gift` lock the gift they change.

## A credit note is voided, held money goes back, terms and references are whose they are (unreleased, not tested)

- D-2186: a credit note's void asks its own sum; `give_part_back` roots on the
  payer; a stored paper is locked before it is withdrawn.
- An account reference is never answered to another holder; a second opening
  keeps the first terms; default terms start when written (`from_now`).
- Issue says the ledger's sentence.

## Four commands under no account work again (unreleased, not tested)

- D-2144, D-2145: opening an account, recording default terms, booking a payout
  and taking its booking back stopped at every press. Each now says what it
  locks (`Command.no_root`). Needs the kernel that has it.

## The tax and approval points say what they do (unreleased, not tested)

- `billing.line_tax`, `billing.sale_tax` and `billing.approvals` say what no
  giver means and what each call does. No behaviour changes.

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of billing accounts failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the invoice draft's copy button. No check, right or amount changes.

## What makes these records (unreleased, not tested)

- The records nothing names a maker of say in words what makes them
  (`made_note=`); none of them claims one the register could not check.
  Declarations only: no right, road or write changes.

## "Bill what is left" shows the amounts first (unreleased, not tested)

- D-1921: the button shows each amount and what is not billed before the press,
  with no addresses; a sum that changed since is shown again.

## After a restore: records' and access' points (unreleased, not tested)

- D-1795: the two calls a final bill and "in use from" make are said
  (`still_waiting`, `began`).

## After a restore: points of the review (unreleased, not tested)

- "List what may have been billed" is now "Bill what is left, no statement" and works without a restore too (widening); the closing refusal names it.

## No closing statement without its bill (unreleased, not tested)

- D-1795: "Final bill and closing statement" is refused while any charge of the
  account still waits for its invoice, and saves nothing. After a restore, "List
  what may have been billed" bills what is left and keeps what may have been
  billed, without a statement.

## After a restore an invoice says what it replaces (unreleased, not tested)

- D-1795: an invoice issued for something begun before the pause says it
  replaces any earlier one sent between the backup and the pause (layout
  variable `earlier_invoices`; a company's own layout has to place it). Step
  `bi_0051`; requires `app_restores.v1`.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _check, _closing_send,
  _payment_asked, _preview, _same_lines_on, _statement_copy, _statement_paper,
  _statement_period, _used_by. In a company ahead of world time, between
  midnight and one o'clock: a date of today is taken where it was refused as
  later than today (wider), and what ended yesterday counts as ended
  (narrower). Stored moments and days already stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: _fmt,
  act_content. Only new figures; none already agreed, stored or posted
  changes.

## Payment terms are recorded (unreleased, not tested)

- D-1815: "billing.terms.record" and ".record_default" read an id the answer
  does not have, so they failed and saved nothing.

## Names at the front door (unreleased, not tested)

- `obstacles`, `contract_type_at`, `record_account_terms`, `ReopenAccount`, `create_billing_account` are given by `dotmac_billing` itself.

## An account's words at the front door (unreleased, not tested)

- D-1759: `accounts_in_words` is exported; `holder=False` leaves out whose it is.

## A box finds accounts by name (unreleased, not tested)

D-1743: by the holder's name or the customer's number or name; a closed account
is refused by its name.

## Two accounts never read the same (unreleased, not tested)

D-1743: a customer's accounts are numbered in the order they were opened; an
account of no customer says the day it was opened, and four characters of its id
where that is not enough.

## An account is named in words (unreleased, not tested)

D-1743: the customer's number and name and the currency (else the holder's name,
else the reference; a further account says which it is) wherever an account is
named, to staff and in the portal. The reference is for search and files only.
Accounts are ordered by currency. No amount and no booking changes.

## A job's step says where it is taken (unreleased, not tested)

- A payout booking's Take back say so (`inside=`, D-1789). No right given, no road opened.

## Customers asked at its front door (unreleased, not tested)

- No behaviour change.

## `invoices_seen` at the front door (unreleased, not tested)

- Issued invoices with the terms of that moment, voided and withholding marks.

## `billing_accounts_seen` at the front door (unreleased, not tested)

- Accounts with their customer and closing day.

## `settlements_seen` at the front door (unreleased, not tested)

- Settlements by their source and key.

## Customer accounts are asked of customers (unreleased, not tested)

- Same rows as before; no table of customers is read here any more.

## The file of daily work (unreleased, not tested)

- Its load is `daily`: automations and outside addresses act as if typed.

## Document rendering is used by its front door (unreleased, not tested)

- What this module takes from document rendering comes from `dotmac_document_rendering` itself.

## Template Studio is used by its front door (unreleased, not tested)

- What this module takes from Template Studio comes from `dotmac_template_studio` itself.

## A refused credit says why while the tax register is off (unreleased, not tested)

Credit, and asking approval for one, showed "failed" with a reference where the
tax register was not answering. They now show the sentence Void shows. Nothing
booked changes.

## Paying credit back says when the amount is unknown (unreleased, not tested)

D-1615: one more reason in words, "It is not known yet what is still to pay".

## Daily totals wait while tax is switched off (unreleased, not tested)

D-1469: no daily total and no control figure is made while the tax module is
switched off; once it is on again each day is sent once, with its VAT. The
month-end list says why a day is not totalled.

## A refused credit says why while the tax register is off (unreleased, not tested)

Credit, and asking approval for one, showed "failed" with a reference where the
tax register was not answering. They now show the sentence Void shows. Nothing
booked changes.

## A bounce while tax was off is booked later (unreleased, not tested)

D-1465: a refused entry that names a tax by id is worded again when it is tried
again. Needs the kernel with `booking.rewords`.

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: Sending a statement and copying a draft can be confirmed.

## Completeness answers (unreleased, not tested)

The entries of `billing.draft_by_document` are data read in the press; none is shown.

## Where statements are loaded (unreleased, not tested)

- Where no bank accounts are kept, "Paid into" says where bank statements are
  loaded (setting `bank_statements_where`, a word the company types). Recording
  a transfer is unchanged.

## A document's own right may make its draft (unreleased, not tested)

D-1346, D-1347: `billing.draft_by_document` and `new_draft(..., by=)`. Issuing, changing and withdrawing keep Billing's rights.

## What must always arrive (unreleased, not tested)

Billing papers, the pay link, pay-back, a bounced payment and a charge paid short: nobody can choose not to get it
(`may_opt_out=False`, D-1391). An administrator can still switch the whole
message off. A choice made before stops counting.

## Old drafts are listed (unreleased, not tested)

- A typed invoice left in draft past a setting's days (180) is listed by the money
  checks, with who can solve it.

## Provider comparison, in pieces (unreleased, not tested)

- The comparison asks about payments 5,000 at a time (D-1189).

## Money of a month, repairs (unreleased)

- Publishes reads of the providers' money held here (settlements, booked payouts, the cash account), so that money flows names no Billing table (not tested).
- The control figure says the VAT hand-over day; the payout booking names its real database rule (D-897, D-905; not tested).

All notable changes follow Semantic Versioning.

## Unreleased

- A payment from before the account was given (also one paid earlier and recorded after): "Make receipt" names whoever held the account then and reaches nobody; send and copy stay refused (D-1059, D-1060, not tested).
- No receipt is made or sent for a payment from before the billing account was given to its customer (D-1028; not tested).
- Paying for others: what lies unused on a customer's part goes back to the payer by the task (`billing.payment.give_part_back`, held by nobody); a bounce takes back what still stands; a whole part is not taken back once anything was freed (off and refusing; not tested).
- A withdrawn invoice draft: recorded time on its lines is billable again and a sold asset's invoice can be made anew (D-1122, not tested).
- Two payments files over the same customers and banks wait for each other: accounts, then banks, are held in one order before the first row (D-1083; not tested).
- Recording a payment (also a list's payment, the order deposit and the payments file) where a bank account of that currency can be chosen asks which one, or 'not known' (D-1082; not tested).
- "Why it is another payment" no longer answers for a booked bank line: record a payment, the order deposit, a list's payment and the payments file ask why it is other money in a box of its own (D-1081; not tested).
- The comparison with the statement asks for named, unmatched payments in one question and their notes in pieces (D-1019; not tested).
- Taking a bank naming back takes the money off the account it was booked on, also where the bank's rule was changed since (D-1018; not tested).
- Recording a payment into a bank (by hand, import, order deposit) and "Say which bank" are refused without a reason where a line of that amount near the day was already booked to that bank from the line itself; booking a line and recording a payment into one bank take their turn (D-1017; not tested).
- A payment's page says which bank it is booked to ("a private account" to who may not see it; D-1020; not tested).
- Every module of the package imports alone: it imports the modules that declare the kinds it links to; no load cycle between the invoice draft and its issuing (not tested).
- "For invoice" on recording a payment, the payment import and a bank match:
  that invoice is paid first in the same save, the rest stays unused (not
  tested).
- An invoice made by hand offers only money nothing holds (D-599 H3; not tested).
- `charge_is_covered` leaves held money out (D-599; not tested).
- A copied draft leaves a sold asset's line out; the lines report names a credit note line's credited charge (not tested).
- The preview of Issue asks for the asset sale account as a page does; the posting's refusal is said in words (not tested).
- A draft line may be a sold asset (`asset_sale`): posted to its own role, to the account the asset module names, never to revenue; with books and no account the issue is refused. `draft_with_line` makes a draft with its first line by the ordinary creates (bi_0046, not tested).
- Goodwill given for one invoice comes back, when a credit or void takes it off, as goodwill for any invoice (D-822; not tested).
- A copy of a draft leaves out lines another record made and asset sales, and shows which before it is made (bi_0050, D-821 with D-763; not tested).
- A credit, or a void that is billed again, gives back what goodwill paid as goodwill, after the money (D-783; not tested).
- Goodwill can be kept for a paid charge that has no invoice yet (step `bi_0049`); using it, taking it back and other charges leave it where it is (D-784; not tested).
- Goodwill counts when a prepaid charge is checked, and the invoice paper can
  state it apart from money (D-700; not tested).
- A withdrawn draft is not copied, and withdrawing ends its request for approval (D-763, D-764; not tested).
- The read right of the daily totals and control figures is declared, so a key
  can be given it (not tested).
- An invoice draft can be withdrawn with a reason (step `bi_0048`): final,
  nothing booked, recorded time on its lines is free again (not tested).
- A statement sent to the customer of a given account leaves the hidden invoices out of what is owed; the closing statement starts at the gift also on the same day (D-823, D-824; not tested).
- A customer given an account without its earlier invoices sees the account and pays there; its closing statement starts at the gift; hiding it later ends old links; no gift while a document is prepared; staff see the debts from before as a money check (BA2 to BA6; not tested).
- A billing account, invoice or payment named beside another record is followed
  to its customer again (BA1; not tested).
- An account given to a customer (step `bi_0047`): the customer sees only what
  is added from then on unless the person chooses otherwise; while nothing was
  added it can be taken off again; the database lets a customer be set or taken
  off only with the record of the gift (not tested).
- Public reads for matching a bank line (`bank_matching`) and `invoice_facts`
  (not tested).
- `billing.payout.book` / `unbook`: a provider's payout is booked (bank net, provider fee, the provider's account), sent with the daily total where there are no books; posting role `provider_fee`, catalogue version 2 (D-607; bi_0049; not tested).
- A tax is named by its word in journal lines (D-692); daily totals carry the VAT of their days, each entry of the register once, and a day with only VAT still makes a total (D-606; not tested).
- "Sold assets are booked in another system" counts only where neither assets nor books are composed (not tested).
- A setting "Sold assets are booked in another system" offers the sold-asset line where no assets are kept (not tested).
- A copied draft leaves a sold asset's line out; the lines report names a credit note line's credited charge (not tested).
- The preview of Issue asks for the asset sale account as a page does; the posting's refusal is said in words (not tested).
- A draft line may be a sold asset (`asset_sale`): posted to its own role, to the account the asset module names, never to revenue; with books and no account the issue is refused. `draft_with_line` makes a draft with its first line by the ordinary creates (bi_0046, not tested).
- A credit note states the split's own taxable amount for each rate, and a line under two taxes is the whole basis of both (D-762; not tested).
- A first credit note over taxed and untaxed lines states as taxable amount only
  what comes from the taxed ones (not tested).
- The list of certificates waited for holds only what is still open, at most that; 'The certificate doesn't come' needs its reason (D-766; not tested).
- The tax a customer is expected to keep back is not overdue: the overdue list
  leaves it out and the list by age shows it as "Awaiting certificate" (D-758;
  not tested).
- What a customer is asked for leaves out the tax they keep back; invoices waiting over the setting's days for a certificate are listed; "The certificate doesn't come" makes it owed again (D-676; not tested).
- `withholding_waiting`: what a customer is still expected to keep back of an invoice (not tested).
- Bookings already in this app's books are never put in a daily total (not tested).
- What is still open also counts opening differences and bookings not sent. (not tested)
- Says what of it is still open, so that it is never taken off with unpaid invoices or money held (not tested).
- A sale dated into a closed month is booked on the first open day and keeps its date; the preview says so. (not tested)
- The preview of Issue asks for the asset sale account as a page does; the posting's refusal is said in words (not tested).
- A draft line may be a sold asset (`asset_sale`): posted to its own role, to the account the asset module names, never to revenue; with books and no account the issue is refused. `draft_with_line` makes a draft with its first line by the ordinary creates (bi_0042, not tested).
- Portal: a single payment that paid no part of its invoice is said too
  (`settlements_that_paid`, port `beside`; not tested).
- Portal: a short payment for several invoices says what is left; a second payment
  is said while any of it is unused, on the account page too; a withdrawn or
  credited invoice is not listed as paid (not tested).
- A short payment for several invoices says which are paid and what is left; a
  second payment for a paid invoice says the money is unused; unused money is
  refused for an invoice being paid (not tested).
- Portal: unused money doesn't go on an invoice for which a payment was started
  a moment ago; an invoice that less was received for says so while that money
  is unused; the tickable invoices are read in one go, once per request
- Records say how they end. An invoice draft's lines are typed, changed and removed on its form. (not tested)
- The ageing of an invoice stops at nought, as its page does (not tested).
- Records only its own commands write are now defined (no pages, forms, files or new rights; no change history) (not tested).
- Money received settles what is still to pay, so it pays an invoice that partly waits to be credited (not tested).
- A signed-in customer pays in the portal: one invoice or up to 50 ticked
  together, online or by transfer with its proof, and adds money (top up); the
  invoice and account pages show how to pay by transfer and when a payment is
  being checked. Point `billing.portal_payments`; without its partner nothing is
  offered (not tested).
- A credit note that can't be written while tax is off can wait (`credit_waits.kept`, step `bi_0038`. No money is put on an invoice that waits for its note, so the oldest-first walk takes the next one. `still_to_pay` is what the invoice page, the ageing list and the pay link ask for; a voided invoice ends its wait without a note): the period counts as not paid, it shows on the exceptions page and a job writes it (not tested).
- Daily totals leave out a taking back of what this app's own books hold; the checks see it, and a voided credit note credits nothing (not tested).
- An invoice left open after a waiting credit note was written for less than was held out is shown on the exceptions page (not tested).
- Month end lists no untotalled day where the app has its own books; what was taken back and no total can carry is listed by itself (not tested).
- Bookings are unsent by their marks, not by the day accounting went off; no daily total where the app has its own books; a booking both in the books and in a total is reported (not tested).
- A credit note that can't be written while tax is off can wait (`credit_waits.kept`, step `bi_0038`. No money is put on an invoice that waits for its note, so the oldest-first walk takes the next one): the period counts as not paid, it shows on the exceptions page and a job writes it (not tested).
- A void or credit note of an invoice whose tax stands in the register is
  refused when nothing keeps the register (not tested).
- Issuing a draft points out a standing invoice of the same lines to the account
  within a number of days (30, a setting); the dashboard's count says it holds
  voided ones too (not tested).
- An invoice draft is copied to a new one, without its dates and periods
  (not tested).
- Blocks for the finance dashboard, each shown to who may open its list
  (not tested).
- What customers owe: seen-from day, per currency, unused money in its own
  column beside the ages; the check against billing's books goes account by
  account and says how much is opening balances and how much is not explained
  (not tested).
- An invoice somebody types: the record `invoice_draft` with lines (step
  `bi_0036`), with what each line comes to; point `billing.line_tax`. Drafts are
  listed among the invoices not issued at month close. Not run.
- "Issue" on a typed draft, postpaid: one charge for each line, the invoice,
  its number and unused money put on it, in one save (`by_hand`). Who the
  parties are and how it is paid come from point `billing.invoice_details`;
  setting `billing.invoice_other_date`, off.
- The same for prepaid: paid from unused money in the same save, or refused
  with what is missing. Never a debt.
- A backdated invoice for a customer who pays in advance today must be covered
  too. Prices print as agreed, never rounded to two decimals (not tested).
- `accounts_of_ref`: the accounts opened under an external reference.

- `get_billed_charge`: what was billed for one charge identity.
- A save never leaves a prepaid customer's invoice open (step `bi_0024`, new
  column `documents.closing_rule`, nothing rewritten). Refused by the service:
  posting an uncovered prepaid invoice, and taking a spread back, moving it, or
  reversing withholding, goodwill, a payment spread or a credit note on one.
  Refused by the database at commit for invoices made from this step on.
- A prepaid refund reports the shorter period and the unpaid used days
  (`money_back`, `waiting`); new settings for used days, goodwill, what is paid
  first and deposits.
- Fixed: a prepaid refund was not credited, the account's terms were compared
  wrongly.
- An invoice due before its own date is refused (`due_before_issue`).
- A rated charge that names no VAT rate is refused (`tax_rate_missing`), an
  exempt or zero rate being stated; setting `billing.tax_rate_required`, on.
- `money_back.credit_invoice`: a credit note on a paid invoice frees what was
  paid. `money_back.give_money_back`: a refund from unused money first; a
  prepaid customer's invoices are credited by what leaves them.

Nothing of this has been run.

## 0.1.0a19 — UNRELEASED

Adds the read-only opening-fact admission reader for Accounting's held-release
rule: `get_opening_fact_admission_v1` and `list_opening_fact_admissions_v1`, with
their frozen contracts (`GetOpeningFactAdmissionV1`, `ListOpeningFactAdmissionsV1`,
`OpeningFactAdmissionV1`, `OpeningFactAdmissionPageV1`, cursor). The answer is
total over V5 opening facts and reports the admission STORED on the posting
consequence (`pre_seal`, `post_seal`, `held_release`), never recomputed from
time, bound to the receipt, window, seal, hold admission, the receipt's variances
and their V6 facts, the economic cutoff and the partition key, sealed by an
`evidence_digest` (domain `billing.opening.fact_admission.v1`). Every check passes
or the call refuses with a named code: `fact_not_found`, `fact_digest_mismatch`,
`fact_version_unsupported`, `admission_evidence_missing`,
`admission_window_mismatch`, `admission_evidence_conflict`, `admission_unwind`,
`admission_evidence_tampered`, `admission_route_unsupported`. The
`with_activity_v1` route is reserved and always refused. No write, migration,
fact encoding, posting schema or admission behaviour changes.

## 0.1.0a18

A credit void now restores only the tax closeout still active after deallocation.
An adjusted reversal keeps its predecessor reference and states the balanced
lines explicitly so Accounting cannot reverse the entire original journal twice.
Reversing a deallocation no longer reinstates a voided credit's tax closeout.
A separate full reallocation before the void can still recognize settled tax
early. See the README for the sequence and amount.
No released migration, fact encoding or posting schema changes.

## 0.1.0a17

GAP-7 B1: the billing posting projection (design GAP7-DESIGN-20261207 section 9;
accounting's intake is PR #1225). Allocated after the tagged a16. Adds `bi_0022`
(append-only, tenant plane); no fact V1-V7 byte and no released migration changes.

**Widens the restricted opening principal's DML closure by one table.** A product
that provisioned the principal by the bi_0009 closure must also grant it `SELECT,
INSERT ON mod_billing.posting_consequences` (tenant plane only) BEFORE upgrading:
an opening fact now writes its consequence in its own transaction, and without the
grant every opening write fails closed with `InsufficientPrivilege`. Nothing on
`posting_tax_*` or `settlement_cash_destinations`; no UPDATE or DELETE; FORCE RLS
still applies. The migration issues no grant (provisioning is product-owned and has
no declarative home in this repository beyond the migration docstrings).

- Every accounting fact now has exactly one account-free **posting consequence**,
  an instance of `accounting.posting.consequence.v1` with `owner = billing`: roles
  (`receivable`, `customer_credit`, `prepaid_funding`, `revenue`, `sales_discount`,
  `output_tax_unsettled`, `output_tax_settled`, `withholding_receivable`, `cash`,
  `non_cash_credit_cost`, `opening_*`), structural keys (`revenue_class`,
  `tax_code_id` else `treatment_code`, `destination` else `source`, ...) and signed
  integer minor units. It is written in the fact's own transaction at
  `_post_group` and enqueued as the new outbox type `billing.posting.consequence.v1`;
  a refused projection refuses the money command. Platform-plane facts write none
  (the intake scope is a tenant).
- `posting_catalogue.catalogue_data()`: the role catalogue as published data (never
  an import in accounting). `posting_projection` / `posting_vat` re-home the ERP v2
  dispatch, lane rule and settled-tax share arithmetic (cash-basis release formula,
  verbatim) onto roles. Billing always emits both tax roles; accounting applies the
  output-tax timing setting.
- `bi_0022`: `posting_consequences`, `posting_tax_positions`,
  `posting_tax_movements` (a trigger keeps `0 <= R <= D`) and
  `settlement_cash_destinations`.
- `AcceptSettlementV2(AcceptSettlementV1)` adds `cash_destination_ref`; the V1
  command, fingerprint and stored bytes are unchanged.
- `unprojected_fact_ids` is a read-only completeness check (no repair).
- `WHT`: a discharge whose frozen component has no `tax_code_id` is refused
  (`wht_tax_code_unresolved`), so stamp duty can never fall into WHT.
- Opening facts carry `opening = {window_ref, admission}` and no instant:
  `window_ref` is the opening window id (an opening fact with no provisioned window
  is refused, `opening_window_unprovisioned`: a ref no seal summary could match),
  `admission` is `pre_seal` (no seal row existed in the emitting transaction),
  `post_seal` (one did) or `held_release`. `held_release` is stated only by the
  hold-admission command (the V5 import and its V6 variances) and only when the
  held partition's account is the fact's billing account and the seal lists it;
  otherwise the fact is refused (`opening_held_partition_mismatch`). Post-seal
  unwinds and inverses stay `post_seal` (a real Finance decision). Billing does not
  build accounting's `OpeningSealSummary`; it states its own content instead (next
  item). An imported open item that was
  settled before a17 takes no settled-tax position (its history was never
  projected), so a later deallocation is accepted with no tax lines. The imported
  item's opening deferral is pro rata (open / grand total) from the source tax
  snapshots: a departure from the design that must be confirmed before the first
  production opening import (positions are append-only).
- A structural placeholder is stated under its own key name `unkeyed_reason`
  (`no_revenue_class`, `tax_evidence_mismatch`) with a matching `memo_code`, so a
  `revenue_class` or `treatment_code` wildcard cannot absorb it.
- V6 `recognised` posts against `opening_variance_suspense{lane}` (not the lane role)
  and the role is no longer a wildcard: each lane is mapped explicitly (clearing: the
  suspense account; carried: the lane's control account). It nets recorded's suspense
  to 0 per lane (R2 section R2c, option a).
- V6 recorded/voided: suspense is the negation of the lane line a recognised
  variance emits, so record then recognise nets suspense to 0 on every lane
  (design section 4's credit-lane row has the sign backwards).
- `AcceptSettlementV2` with a destination is refused on the platform plane.
- `unprojected_fact_ids` lists every fact with no consequence, including every fact
  from before this release on an upgraded tenant (there is no projection floor yet).
- `summarize_opening_seal(db, scope, *, window_ref) -> OpeningSealSummaryV1 | None`
  (read-only; billing's own frozen type, which structurally satisfies accounting's
  `OpeningSealSummaryLike`; binding it as accounting's source port is the
  composition's): `None` while unsealed or when `window_ref` is not billing's
  window, else the window ref, the real seal instant, `pre_seal_count`, the chain digest and
  `held_partition_keys`. Item set: the window's `pre_seal` consequences only
  (`post_seal` and `held_release` are excluded), ordered by `sequence` by code
  point; chain: `summary_chain_digest` takes `(document_id, version, fingerprint)` in `sequence`
  order (order-significant, never sorts; `sequence_ordered` orders rows by code
  point; sequences are unique within a summary or the read refuses
  `opening_seal_sequence_duplicate`) and chains `h0 = 64 zeros`,
  `h = sha256(canonical_json([h, document_id, version, fingerprint]))`; held keys ascending and unique.
- A reversal whose predecessor has no consequence (a fact from before this release)
  is a `post` with `exact_negation = true`, `reverses` set and `lines: []`:
  accounting reverses the posted journal itself.
- The accounting digest pin lives in `posting_pin` (final `7b7c31ba...`); its
  kit-backed tests run against accounting's kit (on main with #1225).
- `bi_0023`: the opening receipt, window, capture, lot, basis and posting guards parse the
  large `evidence` json once per trigger invocation (the ~23.5 MB manifest needed several GB
  for one receipt INSERT), and the window UPDATE guard compares columns instead of
  `to_jsonb(NEW/OLD)`. Every check keeps its meaning; receipts still embed the full manifest.
  The seal and hold-admission guards (`guard_opening_hold_admission`,
  `opening_closure_defects`) parse the large evidence once too.
- Opening apply time: stored opening evidence (window, receipt, basis rows) is decoded
  once per content digest instead of once per read, type hints and type shapes are cached
  per class, and each decoded value validates its own subtree once. No validation is
  removed: every distinct payload is still fully decoded and checked, and the digest is
  recomputed on every read. No contract, digest or fingerprint changes.
- Commit-time opening checks run once per group, from a private queue. The deferred row
  triggers `check_[platform_]opening_account` / `check_[platform_]opening_posting` now only
  enqueue `(transaction, kind, group)` into `opening_check_queue` (`platform_opening_check_queue`),
  a table no application role has any privilege on (SECURITY DEFINER trigger functions with `search_path = pg_catalog, pg_temp` write it, and EXECUTE on them is revoked from PUBLIC; `opening_[platform_]invoice_room_at`, which every run function calls, is pinned the same way because it declares `record` variables a temporary domain could capture); one
  deferred constraint trigger on the queue runs the full, unchanged check
  (`run_[platform_]opening_account_check` / `run_[platform_]opening_posting_check`) once per
  group at COMMIT and deletes its entry first, so `SET CONSTRAINTS IMMEDIATE` followed by more
  writes re-checks. Every refusal predicate is unchanged. The row triggers are now plain
  `AFTER INSERT` triggers (still deferred on `documents` and `opening_historical_discharge_claims`,
  whose group is only known at COMMIT), which keeps the order in which independent deferred
  refusals are raised.
- Opening apply time: decoded evidence and construction-time validation are scoped to one
  apply call (`opening_apply_scope()` wraps a whole partition loop so the window decodes once;
  the ERP CLI must wrap its loop in it); the just-written receipt is seeded into the decode
  cache (the stored payload's digest is recomputed on read); equal manifests share one
  fingerprint (pinned by a test against the canonical encoder).

## 0.1.0a16 — UNRELEASED

Withholding transaction-side refusal and a discharge record read (W04 follow-ups;
Michael's rulings 2026-11-28). Allocated after the published a15; it changes no
DDL, grant or migration (`bi_0021` is still the head). a15 is published and tagged
(`dotmac-billing-v0.1.0a15`); a16 chains after it.

- Expected-withholding Tax evidence must carry the Tax transaction side
  `withholding`. New writes that carry another side are refused with
  `billing.withholding_transaction_side_invalid` before any write, at: obligation
  intake (rated V2 and V3 evidence), the withholding freeze command, the issue-time
  freeze of stored obligation evidence (fail closed) and the discharge command
  (V1 and V2 evidence). The shared evidence validators and the decode of stored rows
  are not tightened, so stored evidence still reads.
- Additive read `get_withholding_discharge_record(db, *, scope, discharge_id)`
  returning `WithholdingDischargeRecordV1` (discharge, account, document and posting
  group ids, `reverses_discharge_id`, `occurred_at` = the posting group's business
  time, `recorded_at` = the row's database transaction timestamp (`now()`), and the validated
  `WithholdingDischargeEffectV1`). Both planes, explicit scope, read only. The
  posting group must be on the same plane and account and of the matching withholding
  kind, else `withholding_evidence_corrupt`; an unknown id is `not_found`.
  `WithholdingDischargeEffectV1` and `AccountingFactV2` are unchanged.

## 0.1.0a15 — UNRELEASED

Post-seal opening late items (R8; design approved by Michael 2026-11-27) and a
public read of the source tax snapshots of imported open items.
a14 is published and tagged (`dotmac-billing-v0.1.0a14`); `bi_0021` chains after
`bi_0020_withholding_releases`.

- `bi_0021_opening_late_items`: append-only `opening_late_items` (tenant plane only,
  forced RLS, `SELECT, INSERT` for the online role, `refuse_mutation`). A row is a
  debit (a late source open invoice, positive `receivable_delta`), a credit (a
  source credit note applied to one open invoice, negative) or the exact negation
  that reverses one. Source identity is typed (installation, source system, key,
  number). The admission trigger requires the sealed window and its capture
  namespace and `dual_control = 'off'`, locks the account then the document, and
  keeps the invoice room within `[0, base]` (so a credit stays within the room and
  a debit is reversible only while untouched). A credit also stays within the room
  not claimed by undischarged frozen expected withholding. A debit is refused
  for any key in the sealed window's manifest (held partitions included, so a
  held partition's later admission never meets a late debit for its key), for a
  key carried by an opening basis, and for a key with an unreversed debit;
  re-recording takes the next generation. The credits of one source note stay on one account within its total.
  A deferred check requires one item, one V7 fact and one receivable effect per
  R8 posting group. `authoring_mode` gains `opening_late_item`.
- `opening_invoice_room_at`, `has_live_invoice_issuance` and
  `admit_opening_exposure` are rewritten by replacing exactly one occurrence of a
  fixed fragment (the `bi_0019` precedent); the rest of each body is byte-identical
  to `bi_0008`. Additive triggers refuse a generic void of an opening late document (or
  one with a net opening late credit) and a generic reversal of an R8 group.
- `record_opening_late_debit`, `record_opening_late_credit`, `reverse_opening_late_item`
  (module `dotmac_billing.opening_late_items`), tenant scope only, behind permission
  `billing.opening_late_item.record` (default role `admin`, like
  `billing.withholding.release`). Billing books no revenue and no VAT; an R8 credit posts
  no VAT.
- `AccountingFactV7` (`billing.accounting.fact.v7`), getter `get_accounting_fact_v7`.
  Effect kinds `opening_late_debit_recorded`, `opening_late_credit_applied`,
  `opening_late_item_reversed`; one receivable effect (debit positive, credit
  negative, reversal the exact negation, linked by `reverses_fact_id`).
- Public read `get_open_item_tax_snapshots` returns the source per-document tax
  snapshots. For an imported open item they come from the verified original
  document stored with its opening basis (the restricted opening principal writes
  no new rows, and gains no grant); for an opening late debit they are its
  per-document `applied_tax_snapshots` rows. Native documents are refused; tax
  non-zero with no snapshots is refused `open_item_tax_snapshots_unavailable`;
  they must sum to the document tax. No backfill and no new write at import.
- Current limitation (not a design choice): a window that binds
  `dual_control = 'on'` refuses every opening late item
  (`opening_late_item_dual_control_unsupported`); two-person approval for these
  items is not built yet.
- The late-item reads in the rewritten functions are gated so the opening principal
  needs no SELECT on `opening_late_items`: the room function reads late credits
  only for an account that has a late posting group, `has_live_invoice_issuance`
  calls a separate plpgsql helper only for late documents, and
  `admit_opening_exposure` keeps its original condition and checks late items only
  after it fails. A role that cannot read the table and computes room on an account
  that carries late items is refused (fail closed); the online role, `app_user`,
  has the grant.
- Once an account has any opening late item, its opening import can no longer be
  reversed (`opening_import_has_late_items`, checked in `reverse_opening_account_import`
  and `reverse_opening_account_import_v2` before any room or position read), even
  after the late items are reversed, because late posting groups are append-only.
- A document read `get_opening_late_item`. Generic `void_document`, the withholding
  freeze and `reverse_posting_group` refuse opening late documents and groups.

## 0.1.0a14 — published 2026-11-26

Release of frozen expected withholding (Q-F; design approved by Michael 2026-11-25
at its defaults). a13 is tagged; `bi_0020` chains after `bi_0019_opening_dual_control`.

- `bi_0020_withholding_releases`: append-only `withholding_releases` (tenant plane
  only, forced RLS, `SELECT, INSERT` for the online role, `refuse_mutation`). A row
  is a positive release or the exact negative undo (`reverses_release_id`); it links
  to the frozen component by row id (composite FK), is idempotent by `command_id`,
  and carries `reason` (required) and `evidence_ref` (optional). `recorded_at` is
  stamped by the database clock. The admission trigger locks the document and keeps
  `0 <= discharged + released <= frozen`; `cap_withholding_component` is replaced so a
  discharge also counts releases.
- `release_withholding_component` / `reverse_withholding_release` (module
  `dotmac_billing.withholding_release`; the undo is not re-exported at top level).
  New permission `billing.withholding.release`, default role `admin`, checked through
  the wired `ActorPermissionReader`; no maker-checker. A release removes only
  Billing's own expectation, so it raises the cash the invoice requires and reduces no
  debt. Residual of a partly discharged component can be released; undo is allowed
  while the invoice still has the room. No Tax write, no Tax seal read.
- Cash requirement is now frozen minus discharged minus released; a discharge after a
  release is refused by the service and the database cap.
- No posting group, AccountingFact, exposure or position row (the GL never booked the
  expectation). One outbox event `billing.withholding.released.v1` (ids only) on a
  release; none on an undo.
- Reads: `get_withholding_release`, `get_withholding_component_position`.
- No backfill; existing components read `released = 0`.

## 0.1.0a13 — UNRELEASED

Account terms (approved 2026-11-16; new owner work). a12 was published (tag
`dotmac-billing-v0.1.0a12`); `bi_0018` and later are unreleased and chain after
`bi_0017_open_documents_index`.

- `bi_0018_account_terms`: two append-only tables on both planes with forced RLS
  (tenant plane), `SELECT, INSERT` only for the online role and the shared
  `refuse_mutation` trigger. `billing_account_terms_versions` holds dated versions
  of an account's own terms (contract type prepaid|postpaid, period
  daily|monthly|quarterly|annually, postpaid billing timing period_start|period_end,
  postpaid grace as an interval; each nullable, NULL = use the tenant default).
  `billing_terms_defaults_versions` holds the tenant default (all four NOT NULL).
  Unique per (tenant, account, effective_from, recorded_at) and (tenant, effective_from, recorded_at).
  Back-dating is refused in the database: a BEFORE INSERT trigger stamps
  `recorded_at` from the database clock and refuses `effective_from < recorded_at`.
- `record_account_terms(RecordAccountTermsV1)` and
  `record_default_terms(RecordDefaultTermsV1)`: append-only typed commands in the
  caller's transaction (no commit, no Python clock read). A back-dated or duplicate
  `effective_from` is refused (`billing.terms_back_dated`,
  `billing.terms_version_exists`).
- `get_effective_account_terms(db, scope=, account_id=, at=) -> AccountTermsV1`:
  per term, the account's latest version with `effective_from <= at` if that term
  is set, otherwise the latest default; each term carries its source
  (`customer`|`default`) and the version id. No default at `at` refuses
  (`billing.terms_default_missing`). Callers read the terms at the start of the
  period they charge, so Billing needs no period arithmetic.
- Correction before effect: uniqueness is `(…, effective_from, recorded_at)` on both
  planes and both tables, so a later-recorded version at the same `effective_from`
  supersedes the earlier one (both rows stay; resolution takes the latest recorded,
  then highest id). Identical content at that instant stays refused
  (`billing.terms_version_exists`); a version already in effect still cannot be
  superseded (back-dating refusal unchanged). Conflicts use `conflict_savepoint` and
  map by constraint name. README documents the cutover order.
- No behaviour change to any existing Billing command.

R9 public reads of V2 and V3 accounting facts (approved 2026-11-20).

- `get_accounting_fact_v2(db, scope=, fact_id=) -> AccountingFactV2` and
  `get_accounting_fact_v3(...) -> AccountingFactV3`: pure reads of the stored facts
  (no migration, no write), verified like V1 (digest, envelope, posting group,
  posting effects) plus withholding-discharge or non-cash-effect rows. A wrong-version
  id is `not_found`. For ERP's GL mapper.

Receivable control position and optional opening two-person approval (approved
2026-11-19).

- R1 `get_receivable_control_position_v1(db, scope=) -> ReceivableControlPositionV1`
  (also `ReceivableControlCurrencyV1`, `RECEIVABLE_CONTROL_POSITION_CONTRACT`
  `billing.receivable.control_position.v1`): a pure read, no migration. Per currency,
  exact minor-unit sums of the latest V2 position of every account in scope plus a
  domain-separated per-currency fingerprint. The caller owns a `READ ONLY`
  `REPEATABLE READ`/`SERIALIZABLE` transaction (refused otherwise); on the tenant
  plane `app.current_tenant` must equal the scope. An incomplete history, a foreign
  source owner or a precision conflict is refused, never summed. `open_documents` is
  not in v1. The fingerprint encoding is documented in the README with a pinned
  golden vector.
- R4/R4b `bi_0019_opening_dual_control` (both planes, additive, no downgrade):
  `OpeningWindowV1.dual_control` (`"off"` | `"on"`, last field, default `"off"`) is
  bound in the immutable window evidence and attested by the provision verifier. It
  decides whether held-partition admission, opening variance resolution and control-gap
  resolution need an Approvals maker-checker. **Widening:** under `"off"` no approval is
  required, a supplied approval is refused rather than ignored, and every other check
  and the audit record stay. Windows provisioned before this migration read as `"on"`
  and behave and store exactly as before. `opening_hold_admissions.approval_request_id`
  becomes nullable; the window guard requires `dual_control` to be `"on"` or `"off"`;
  the hold-admission, variance-event and gap-event guards read the bound policy
  (new helper `opening_resolution_approval_ok` per plane). Contract changes:
  `AdmitHeldOpeningAccountV2`, `RecogniseOpeningVarianceV1`,
  `ConfirmOpeningVarianceEvidenceV1` and `OpeningVarianceResolutionRefV1` take
  `approval_request_id: UUID | None`; `OpeningHoldAdmissionV1.approval` may be `None`;
  an `AccountingFactV6` resolution block has a null request id and no approvers under
  `"off"`.

## 0.1.0a12 — published 2026-11-12

a11 was published on 2026-11-10 (tag `dotmac-billing-v0.1.0a11`); a12 adds the
B lane and the entries below. Migrations here (`bi_0015` and later) are unreleased and
chain after `bi_0014_opening_variance_ledger`.

- B1 (`bi_0015_line_price_version_fk`): a composite foreign key
  `document_lines(obligation_id, price_source_version)` references the rated
  obligation's `(id, price_version_id)` (tenant-qualified on the tenant plane),
  so a rated line can only bill at the price version its obligation was rated
  at. The key is MATCH SIMPLE: credit-note lines (no `obligation_id`) are
  exempt, and opening-import invoices carry no document lines. The constraint is
  added `NOT VALID` and `VALIDATE` is attempted; if existing rows violate it the
  constraint stays `NOT VALID` with a constraint comment naming the manual
  exceptions review. No row is repaired or rewritten. Adds the target unique
  key `rated_obligations(id, price_version_id)` on both planes.

- B2 (`bi_0016_withholding_components`): expected withholding is frozen at
  issue as structural rows. `document_withholding_components` holds one
  immutable row per elected expected-withholding component of a `dotmac-tax`
  determination (positive amount, evidenced by a Tax party classification id;
  source owner pinned to `dotmac-tax`). Applicability, rate and amount are
  Tax's alone; Billing freezes and verifies, it selects and calculates nothing.
  An invoice with no elected component has nothing a discharge can reference:
  `accept_withholding_discharge` refuses it (`withholding_not_elected`), refuses
  evidence that differs from the frozen result
  (`withholding_evidence_differs_from_frozen`) or a non-Tax owner
  (`withholding_tax_owner`), and refuses a draw above the frozen amount
  (`withholding_exceeds_frozen_component`). The discharge table gains a
  composite foreign key on the component identity it already stores
  (added `NOT VALID`; `VALIDATE` is attempted and pre-existing discharges leave
  it `NOT VALID` with an exceptions-review comment; nothing is backfilled or
  repaired) and a BEFORE INSERT guard that keeps each component's net accepted
  amount within `[0, frozen amount]`. The one-acceptance-per-component unique
  index and permanent source claim are unchanged.
- B2: add `freeze_issued_invoice_withholding` (`FreezeIssuedInvoiceWithholding`),
  the governed command for an issued invoice that has no frozen components
  (any issued invoice without a freeze, for an authorized actor). It takes a V2
  dotmac-tax expected-withholding determination evaluated as of the invoice's
  issue date (election = its party classification) and does not trust it:
  - the determination must name the commercial source of exactly one line of the
    invoice and equal the original facts that line positively retained; a line
    whose retained evidence is V1 must be named explicitly (`line_id`);
  - each base equals the line's source amount (plus the referenced prior tax for
    a dependency-tax base);
  - dotmac-tax must return the sealed determination through the assembly-wired
    `TaxSealReader` (none wired: refused): identity, fingerprints, date, every
    original fact and the elected components (code, rule, base, rate lines,
    amount, and the sealed prior-tax amounts a dependency base folds in) must equal what the caller offered, and the rows are built from
    Tax's values;
  - one Tax determination backs one live invoice for late freezes
    (`withholding_freeze_determination_in_use`; a voided invoice releases it).
    The service refuses first, and the admission trigger enforces it for
    `late_freeze` rows under an advisory lock on (plane, tenant, determination),
    reading liveness through the same `has_live_invoice_issuance` rule the
    receivable-backing resolution uses (SQLSTATE 23505);
  - the frozen total is capped at outstanding plus withholding already accepted.
  The rows carry the bound line's obligation and are the same append-only rows
  issuance writes (`origin = 'late_freeze'`, with command id, actor, reason and
  the determination reference); the command never mutates the invoice.
  Idempotent on `command_id`; refused when components exist, for a credit note,
  void or non-live invoice, or when the determination is not as of the issue
  date. Tenant plane only; the platform plane stays fail-closed
  (`withholding_freeze_platform_unsupported`). A component's document and
  obligation must be a line of that document (composite key on `document_lines`)
  and a document has a single freeze (same origin and command id, serialized by
  the document row lock in the admission trigger; `command_id` is NOT NULL for
  every origin, issue rows carrying `issue:<document id>`). Afterwards the
  discharge foreign key, cap guard and credit-draw cap apply unchanged.
- B2: new permission `billing.withholding.freeze` (manifest `PermissionSpec`,
  default role `admin`) and two assembly-wired ports, `ActorPermissionReader` and
  `TaxSealReader` (`TaxDeterminationSealV1`, `TaxSealedComponentV1`,
  `TaxSealedLineV1`). The command refuses with no reader wired. `holds` authorizes
  the actor the caller names, not the caller: the route must use
  `permission_guard("billing.withholding.freeze")`, pass the authenticated party
  that guard returns as `actor_ref`, and the assembly must wire
  `ActorPermissionReader` over `dotmac_kernel.deps.authorize_party`. When the
  assembly installs billing, its explicit `starter.admin` grant list must add the
  permission by hand.
- B2: an opening-imported invoice (it has an `opening_receivable_bases` row) is
  refused with `withholding_freeze_opening_import_unavailable`, detected
  structurally. It has no line source and billing accounts carry no party
  reference; the branch waits for a party mapping from the dotmac_sub_thin
  composition.
- B2: `apply_available_credit` may draw at most the invoice's outstanding
  receivable less its undischarged frozen withholding
  (`credit_exceeds_non_withholding_room`), so credit is drawn before the
  discharge and can never consume the reserved withholding. Cash allocation and
  non-cash credit are unchanged.
- B2: add `WithholdingCashRequirementV1` (salvaged from the superseded #1006,
  without its tax code): a read-only quote of cash required from an invoice total
  and a Tax-owned withholding amount.

- B3: add `get_account_statement` (`GetAccountStatementV1` ->
  `AccountStatementV1`): a read-only, lock-free projection of one account's
  posting groups in one currency over a half-open `occurred_at` window, ordered
  by `(occurred_at, source_version)`, with opening/closing and running balances
  for the three lanes (never netted) and a sealed SHA-256 digest
  (`compute_account_statement_digest`, recomputable by a consumer; the dataclass
  verifies it on construction). Anchored to the ledger watermark read, bounded to
  5000 lines (`statement_too_large`). No DDL, no write, no event.
- G1 (money-flows, export-only; no behaviour change): the existing owner
  commands and their command types become part of the declared top-level
  `__all__`, so a composing app can call them under ADR 0024 §14. Functions:
  `accept_settlement`, `allocate_settlement`, `accept_withholding_discharge`,
  `apply_available_credit`, `deallocate_settlement`, `refund_settlement`,
  `reverse_posting_group`, `reverse_withholding_discharge`,
  `reverse_cash_credit_draw`, `reverse_non_cash_credit_application`,
  `void_document`, `issue_document`,
  `issue_credit_note`, `grant_non_cash_credit`. Commands: `AllocationCommand`,
  `ApplyAvailableCreditCommand`, `DeallocationCommand`, `RefundCommand`,
  `ReversePostingGroupCommand`, `IssueDocument`, `IssueCreditNote`
  (`AcceptWithholdingDischarge` and `GrantNonCashCredit` were already
  exported). Opening lane entry points: `import_opening_lane_partition`,
  `admit_held_opening_lane_partition`, `seal_opening_lane`,
  `OpeningLaneAssemblyAuthorityV1`, `OpeningLanePartitionResultV1`.
  `void_document` has no command type. This is a declared-public-API
  commitment, not a control relaxation.
- G2: add `list_open_receivable_documents(db, *, scope, account, currency,
  cursor=None, limit=100)`, a read-only, RLS-scoped page of an account's open
  (`open` or `partially_resolved`), collectible invoices in one currency, each
  with `document_id`, `issued_at`, `due_at`, `collectible_receivable`,
  `service_ref`, `source_version`, `financial_state` and `due_at_basis`
  (the existing `DueDateBasisStatus`: a native invoice's `due_date_basis`, or an
  imported item's collection and basis, so `unknown_unverified` is distinguishable
  from a verified date)
  (`OpenReceivableDocumentV1`, `OpenReceivableDocumentPageV1`,
  `OpenReceivableDocumentCursorV1`). Every entry is re-derived through
  `get_document_exposure`, so a corrupt or stale exposure refuses the call.
  Billing applies no policy ordering: pages follow the stable
  `(issued_at, document_id)` keyset, the limit is 1 to 200, and one call scans
  at most 1000 candidates (a page may be short while `next_cursor` is set).
  The caller (flows) orders by policy. No table.
- G2 (`bi_0017_open_documents_index`): a partial index on `documents`
  `(tenant_id, billing_account_id, issued_at, id)` and on `platform_documents`
  `(billing_account_id, issued_at, id)`, both `WHERE document_kind = 'invoice'
  AND issued_at IS NOT NULL`, serving the read's keyset. An index only: no
  column, constraint, grant or row change; the downgrade drops only the indexes.

## 0.1.0a11 — published 2026-11-10

- Breaking for adapters: `NumberingProvider.allocate` now also receives a
  required `document_reference`, the stable identity of the document being
  numbered (an invoice: `billing:<document id>`; a credit note: the
  command-stable `billing:credit:<correlation id>`, never a per-execution
  value). A locked or enrolled Numbering series requires it; the adapter decides
  whether to forward it for a series that does not accept it.
- Add `discounts` (`DiscountSnapshotV1`) to the one rated intake Sub uses,
  `AcceptRatedObligationV3`; no other intake version changes. `pre_tax_amount`
  is the net taxable base and the gross is net plus discounts. Discounts are
  retained in the existing immutable obligation envelope (only when present, so
  a10 bytes and replay fingerprints are unchanged; no DDL). Issued line facts
  carry the real `discount_total` and snapshots. Malformed or duplicate
  discounts, and Tax determined on a base larger than the net, are refused.
- Add `get_document_exposure` (latest sealed per-document exposure, re-verified
  against receivable resolution; imported items return the opening-owned V2),
  `get_document_withholding_evidence`, and `list_accounting_facts`: a
  total-ordered keyset-paged accounting-fact index, and
  `summarize_accounting_fact_window`, the separate once-per-window-close count
  and chained digest. A consumer closes a window only after a summary taken at
  least one settle interval after its end, because `occurred_at` is business time.
- Refuse a document whose lines carry different `service_ref` with
  `exposure_service_ambiguous` at drafting, issuing and exposure derivation,
  because exposure is anchored to the first line.
- An unlinked taxed credit needs no new code: a credit note always requires an
  issued invoice and non-cash grants carry no tax.
- Adapters should raise a number collision as
  `BillingRuleViolation("document_number_collision")`; Billing does not import
  Numbering and does not map it.
- Write-off needs no new command: it is a `grant_non_cash_credit` whose
  classification category is a policy value, restricted to the document and
  applied on issue. Choosing credit note or grant is the caller's policy.
- Not changed: a credit note larger than the open receivable is still refused
  (`credit_exceeds_receivable`). Excess is composed above Billing (unapply prior
  discharges, then issue the full credit note); Billing gains no excess path.
- Source preparation only; hosted CI and publication remain required.
- ST-3 (recorded widening D-5; includes unreleased `bi_0013`): the opening seal
  records a hold list (`SealOpeningWindowV1.held_account_ids`); one held partition
  per command may later be admitted by `admit_held_opening_account_v2` with a
  reviewed disposition digest and an Approvals maker-checker decision (port only;
  tenant-plane hold awaits approvals 0.1.0a9). A deferred constraint trigger makes
  its `opening_hold_admissions` audit row mandatory. `seal_opening_window` accepts
  an `authority_switch` participant inside the seal savepoint; its
  `OpeningAuthoritySwitchReceiptV1` is stored append-only. `opening_lane` is the
  import-specific assembly authority port.
- ST-4 (A10 gate and held-draft rules superseded by the ST-4c projection below):
  opening admissibility as data (`opening_admissibility`): a reviewed rules
  document (digest-identified, closed schema) plus the A10 account classes
  decide account-level admissibility (A10 `opening_exact` and post-cutover
  `match`; D-2). Every census blocking code is blocking: no rule relaxes,
  drops or carries a finding, and an unlisted code is blocking. Every held
  partition has exactly one reason from a closed, rules-ordered set. Every
  member account of a reseller partition must pass A10. A held partition that
  is not admitted leaves the manifest and is routed to governed correction; the
  decision record (`admissibility.json`) lists every routed-out partition with
  its reason, rows and stated lane figures, plus the exact archived totals.
  There is no manifest-marked hold (ST-4c, Q1): the seal's hold list equals the
  typed operational holds (`target_not_pristine`, `import_refused`) exactly
  (`opening_hold_list_invalid`). Drafts
  are excluded and archived (X1; accounts whose A10 cause is a draft allocation
  are held), V1 gates only status-open documents, D-3 needs a supplied original
  for each, and reseller option A re-keys a managed subscriber's invoices and
  wallet lanes to the reseller account with one `service_ref` per document.
- ST-4: import cost: the command digest binds the manifest by its fingerprint (not its
  body) and the fingerprint/analysis are cached per manifest object, so
  `import_opening_account_v2` validation no longer scales with manifest size
  (15,293 commands: 28 s). The a11 command digest therefore differs from a10's.
- ST-4: scale (F2): the complete-manifest validators run once per run
  (`preview_opening_account_import_batch_v2`, `opening_validation_scope`), the
  rehearsal reporter indexes instead of rescanning, and a manifest-wide
  finding is reported once, not once per partition. Single-command validators
  keep their results and ordering.
- ST-4: land Gap A: a supplied, bound original satisfies the M8-minimal documentary
  check (commit c15afa28).
- ST-4: D-8 Starter-native verifier production profile: `OpeningVerifierProfileV1`
  pins scope, installation, audience, both public-key fingerprints and
  validity/revocation ceilings; `ProfileBoundAuthorityReaderV1` refuses any
  policy outside the pin (unavailable, never verified);
  `build_starter_native_opening_import_verifier_v2` composes the signed a10
  providers. Rehearsal and production audiences are disjoint namespaces.
  Import reversal is never granted. Provision/seal verifiers and Gap C
  (cash lots) are not part of this change.

- ST-4c: opening variance ledger (bi_0014; a11, unreleased). The opening never
  adjusts what it transfers: per partition and lane, `source = transferred +
  sum(variance)` exactly in minor units, no tolerance, no netting. A variance
  (`OpeningVarianceV1`) is an append-only typed record with structural identity
  (window, account, import receipt, currency, lane, basis, reason, source), a
  closed reason policy enforced in Python and SQL, and a lifecycle
  (`recorded -> resolving -> partially_resolved|resolved`, terminal
  `voided_by_import_reversal`). `ledger_lane` (the Sub AR lane) is the only
  money basis; `document_residual`, `stored_balance` and `rebuild` are memo
  bases. Equations E1 (per lane), E2, E3, E4 (`rebuild = T_net + sum V`, with
  `T_net = T_receivable - sum(lot residuals)`; rebuild basis is receivable-lane
  only) and the per-partition count control are checked at window admission
  (`opening_manifest_unclosed`), at import, and by the seal in SQL over every
  control partition minus the held ones. `opening_control_report` is the
  closure report Finance acknowledges; cumulative flow fields appear as history
  rows with no equation. Resolution is per record: `position_corrected`
  (credit note, or a grant applied on issue, for a receivable-lane
  customer-adverse variance only), `recognised` (`recognise_opening_variance`;
  never on a customer-adverse variance; GL class per lane), `evidence_confirmed`
  (memo bases only). Every resolution needs the Approvals port and the database
  checks maker-checker parity with hold admission. A posting group a resolution
  references cannot be reversed (`variance_resolution_locked`).
  Breaking: `OpeningManifestV2` gains `measures`, `variances` and
  `batch_controls` in place, so its shape and fingerprint change in a11 and an
  a10-produced manifest is refused (`partition_measures_missing`). A V5 fact
  embeds the whole V2 manifest, so V5 payload bytes for new imports differ from
  a10 (no V5 fact exists anywhere: zero opening import receipts); the opening
  has never run (zero rows in the opening tables on Sub production and staging).
  A partition with cash lots keeps its credit under the cash control: a
  non-zero unapplied-credit or funding figure, or a credit/funding variance,
  is refused (`credit_transfer_unsupported`) until Gap C (ST-4b). B7 and
  B1/IssueCharge are not resolution primitives yet.
- ST-4c: the projection carries findings instead of dropping or blocking them.
  `carry_as_variance` is a third rules policy (fixed code to reason map, never
  chosen by the rules document): invoice-level `residual_mismatch` ->
  `stored_balance_difference`, `excluded_nonzero_residue` ->
  `closed_invoice_residue`, `negative_residual` -> `negative_residue`, an open
  invoice with `invoice_provenance`, `duplicate_identity`, `source_after_cutoff`,
  `currency_precision`, `settlement_provenance`, `original_evidence_missing`,
  `status_residual_conflict` or `v1_vat_evidence_missing` ->
  `item_not_transferred:<code>` (the item is excluded from T and its residual
  carried), account-level mismatch -> `lane_document_difference`, `unbacked_lane`
  -> `lane_not_transferred:<lane>`. The adapter converts the plan to exact minor
  units: at most one `unexplained_difference` remainder per partition, lane and
  basis, T never adjusted, unattributed control rows in batch scope (no GL fact).
  A10 is no longer an admission gate (W-V1): the new drafter input
  `billing.opening.a10-account-rebuild.v1` (`{account_id, currency, rebuild_net,
  opening_class, post_cause}`, NGN only, exact decimal, credit-positive) gives
  `rebuild_minor = -to_minor(rebuild_net)`, one attributed rebuild memo variance
  per partition (`rebuild_<class>`, else `rebuild_<cause>`, else
  `unexplained_difference`), `a10_missing` / `a10_currency_unsupported` control
  gaps, and `a10_rebuild_required` when the input is absent. The decision record
  adds the routed-out reconciliation (census = manifest + batch + routed-out, by
  invoice rows and by currency and lane) and binds its digest. The read-only
  converter `scripts/billing_opening_a10_rebuild_converter.py` turns the A10
  classified CSV into that input. Not yet carried: reseller fold
  (`reseller_fold_unavailable`) and settlement-level `draft_allocation`
  itemisation; both stay routed out or fall to the lane remainder.
- ST-4c: Add distinct AccountingFactV6 (`billing.accounting.fact.v6`) for ledger-lane opening-variance recorded/voided/recognised/position-corrected facts on effect-free posting groups; V1-V5 classes and literals unchanged; V5 payload carries the a11 manifest. Each fact sits on its own posting group of the same kind;
  `opening_variance_recorded` and `_voided` are written by the opening principal,
  the other two online. `opening_variance_events.fact_posting_group_id` (unique,
  checked at commit) binds each event to its group. The voided fact links the
  recorded one with `reverses_fact_id`; the group's `reverses_group_id` stays NULL.
  `get_accounting_fact_v6` is the verified reader. The three
  `billing.opening.variance.*` outbox types are dropped.

## 0.1.0a10 — released

- Retain complete public Tax V2 dependency evidence and opaque `rv2:` seals,
  original commercial identity, prior references and selected component snapshots.
  Trusted Tax public reads verify owner seals; Billing validates observable
  bindings and includes all copied fields in its original-fact digest and replay.
- Add rated V3 authoring/original facts and a V3 reader retaining V1/V2 support.
  Explicit unique `commercial_sources` exactly match principal wrapper identities,
  retaining distinct original line amounts and identities through obligation JSON,
  multiline original facts and both replay identities. Reject successor
  sets/components at legacy evidence boundaries before persistence.
  Add lossless V2 withholding lineage to the existing discharge owner.
- Reuse immutable bi12 JSON with an explicit versioned array envelope; no DDL.
  Prior audit results are not added to charged invoice tax. Legacy readers,
  evidence and all migration bytes remain unchanged. Tax V2 remains tenant-only.
- Includes the complete a9 evidence and bi12 source allocation. Full hosted CI,
  direct published a8/bi11-to-bi12 migration qualification on both planes and
  verified a10 publication precede adoption; no publication is claimed.

## 0.1.0a9 — unpublished source allocation, superseded by a10

- Add V2 rated invoice authoring and original document facts carrying complete
  Tax-authored determination sets, rule versions, source/result fingerprints,
  ordered components, fixed/progressive lines and exact currency/scale.
- Retain expected withholding solely as an expected display deduction, separate
  from accepted withholding discharge proof and full accounting receivables.
- Add bi12 nullable immutable obligation JSON and final append-only guards.
  Predecessor V1 evidence is never rewritten. The successor public document
  reader verifies and decodes original V1 or V2 facts for presentation.
- Add get_accounting_fact_v1 for scoped immutable original posting/allocation
  evidence, including after linked reversals; no current capacity is inferred.
- This allocation is carried completely by a10; hosted CI and the final a10
  release remain required. It is not an intermediate publication prerequisite.

## 0.1.0a8 — UNRELEASED

- Require Kernel `>=0.1.0a105` for the public exact-root rollback-latch
  observer consumed by opening-window refusal recovery. Published a98-a104
  contain the transaction module but omit this export; a89 remains Billing's
  namespace allocation. This source dependency update does not establish
  Kernel or Billing publication, hosted acceptance, or product adoption.

- Add atomic V2 opening receivables plus cash, preserving original documentary
  invoice totals, individually evidenced historical discharges and exact
  residuals without native issuance, new revenue or historical cash replay.
- Resolve native and imported receivable backing through one owner across
  current allocations, WHT, non-cash, eligible credits and linked inverses.
- Add immutable historical bases, replay evidence, shared live/historical
  source-claim occupancy and truthful imported ExposureV2 on both planes.
- Add distinct V5 opening recognition/full-unwind facts and verified immutable
  queries; retain prior command/fact shapes and permanent source claims.
- Add bi8 scoped affinity, isolation, append-only, current/historical capacity,
  completeness and source-identity enforcement. Source and hosted acceptance
  remain pending; no package adoption or production activation is implied.

## 0.1.0a7 — UNRELEASED

- Add verified cash-only opening import into pristine accounts with immutable
  receipts, source lots and permanently occupied exact cash-source claims.
- Complete deterministic ordinary/opening credit draw, atomic partial/full mixed
  draw inverses, independently evidenced unused refunds and full one-time refund
  corrections, and authority-qualified full import unwind after net uses close.
- Add distinct AccountingFactV4 with actual source effect identities and complete
  source ordering; preserve settlement-only V1–V3 facts and historical retry bytes.
- Add `bi_0007_opening_cash` scoped affinity, append-only, room and completeness
  fences on both planes; preserve accepted rows and migration bytes. No release,
  operational import, adoption or activation is implied.

## 0.1.0a6 — UNRELEASED

- Add provenance-only immutable cash-source claims for real settlements on both
  planes, consumed inside existing settlement acceptance and verified on replay.
  Add `bi_0006_cash_source_claim` after accepted `bi_0005`, backfilling exact
  stored identities without changing money, confirmation or retry evidence.
  Fence older writers: new settlements need their claim at transaction completion.
  No opening money, import command or activation is introduced.

## 0.1.0a5 — UNRELEASED

- Add immutable complete-population opening-manifest contracts and a pure
  cash-only evidence preflight with exact minor-unit controls, ordered cash
  provenance, target bindings and counted refusals. Require an assembly-owned
  verifier for source/cash/migration evidence; candidate hashes establish no
  authority. No opening writer, storage, spendable funding or activation.

## 0.1.0a4 — UNRELEASED

- Refresh the locked draft header and line identities before issuance so a
  concurrent draft edit cannot leave emitted facts with stale totals. Preserve
  pending caller edits and exact replay without completing its transaction.
- Add append-only non-cash grants, applications, partial application reversals
  and unused-grant reductions, with separately linked replacement grants.
- Keep cash funding and prepaid credit distinct. Ordinary account credits carry
  zero tax; immutable versioned classification evidence records policy authority.
- Add bi_0005 grant/effect and V2 position evidence in both persistence planes,
  source-version and per-invoice capacity guards, and V3 accounting facts while
  preserving prior V1/V2 contracts. Older writers require a fenced upgrade.
- Source candidate only; publication, product UI/adoption and production writer
  acceptance remain separate gates.

## 0.1.0a3 — UNRELEASED

- Add invoice-bound withholding acceptance and linked reversal with immutable
  Tax determination evidence. Accepted withholding reduces receivables without
  creating cash or spendable credit; claims and certificate observations remain
  distinct from the accepted financial decision.
- Add append-only withholding effects in `bi_0004_withholding_discharge`, scoped
  account/document links and natural Tax-component duplicate prevention.
- Publish WHT-specific accounting facts as V2 while preserving existing V1
  events and fingerprints. Source presence is not release or Sub adoption.

## 0.1.0a2 — UNRELEASED

- Close line insertion, reparenting, edits and deletion for every issued
  document kind in additive `bi_0003_issued_line_freeze`, with parent-row
  locking and bounded migration table locks. Stage credit-note
  initial lines before issuance in the caller's transaction. Preserve both
  earlier migrations and historical monetary/fact evidence.
- Replay fully credited invoices' exact credit-note commands before mutable
  receivable admission, preserving original keys, fingerprints and effects.
- Add exact-version immutable invoice-fact queries with persisted identity and
  recording metadata, strict typed decoding, scope/plane isolation and raw-JSON
  presentation-digest verification. Reads preserve caller transactions and
  ignore dirty ORM state; malformed or missing evidence fails closed.

- Add typed homogeneous multiline drafts with structural account/obligation
  affinity, exact explicit prices and immutable authoring provenance in an
  additive migration. Keep the released root migration unchanged.
- Preserve all line tax evidence and common FX, revalidate at issuance and
  prevent adding lines to an issued invoice. Exclude unrelated document-owned
  tax/FX rows from credit-note facts.
- Add a typed, atomic cash-backed available-credit draw across confirmed
  settlement sources, preserving allocation provenance and existing financial
  events. Non-cash grants and opening-balance funding remain separate gaps.
- Refuse allocation from reversed settlement funding while preserving exact
  replay of a previously accepted command.
- Rebuild position attestations from persisted numeric values, independent of
  ORM cache scale, preserving the hash algorithm and strict drift refusal.
- Reconcile Sub-first, pay-then-record and open-items-only cutover preparation.

## 0.1.0a1 — historical publication

Publication tag: `dotmac-billing-v0.1.0a1`, peeled commit
`92a1626b16d7e068f92536d8cfcb2ef9b6f270c2`. The historical record is in
`docs/inventories/module-release-legacy-unverified.json`; it does not constitute
a modern wheel-verification receipt or evidence of product adoption.

- First complete Billing V1: frozen obligation, settlement, receivable,
  accounting and invoice-document contracts; one pure financial engine; two
  declared persistence planes; immutable source effects and rebuild hashes.
- Every published command/fact is a closed immutable type, including nested
  party/address/payment/line/discount/accounting-effect values; architecture
  canaries reject `Any`, `object` and unshaped dictionaries at the boundary.
- Make Billing the sole owner of the account/currency `ReceivablePositionV1`
  and invoice-grained `ReceivableExposureV1`, use kernel `Money` on every public
  amount, own financial state without a `reversed` steady state, and preserve
  each exposure's subject/service, service-period and due-date provenance.
- Record exact renderer/file provenance for the Billing-owned official
  artifact relation, with a structural record key, a separate current-row-bound
  repair key, strict semantic mismatch, append-only repair supersession and
  cancellation withdrawal. Artifact creation serializes with cancellation and
  refuses a new medium after a void while preserving historical replay.
- Keep `RatedObligationOutputV1` exclusively on Subscriptions' public surface;
  Billing owns and names only its distinct `AcceptRatedObligationV1` input.
- Emits complete typed accounting and receivable-position payloads through the
  transactional outbox, including applied tax/FX and immutable service-period
  and due-date-basis evidence.
- Ships the `bi_0001_billing` migration with exact tenant RLS and platform
  revokes/grants, including column-only account lock permission, plus live
  concurrency, immutability, isolation and rebuild/hash canaries.
- Declares the exact `dotmac-kernel>=0.1.0a89` and `alembic>=1.13` floors so a
  clean wheel install can import the published migration/linking surface.
- Includes no provider connector, rendering, byte storage, cadence, collections
  policy, product consequence, numbering engine, GL or ERP posting path.
