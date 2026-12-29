# Changelog — dotmac-accounting

## A journal of before the books (unreleased, not tested)

- D-2535: a journal typed, taken from a file or repeated with a day the opening
  balances hold is refused in words, and asked again when it is posted: it stood
  beside the balances and counted twice. Each place says what can be done there; an
  account is not moved on such a day either.
- The day of a set of opening balances is called "Balances at the end of".

## A payment whose claim still waits (unreleased, not tested)

- A line that says `as_settled` is refused while its settled document waits to be
  booked. Today's account answers only for one in the opening balances.

## Two equal amounts of a booked document (unreleased, not tested)

- D-2557: which account belongs to which is read in the order the entry was written
  in, one rule for writer and reader. Only an entry that "Book what was kept" made
  has the kept order; of any other it is refused in words. The two could be
  exchanged in silence.

## The first opening balances ask for refused documents (unreleased, not tested)

- D-2555: a document of their day or before that was refused and still waits stops
  them, by name. "Book again" booked it on top of the balances that hold it.

## The first day of the books can be corrected (unreleased, not tested)

- D-2559: once every set of opening balances is taken back, another day may be
  given, while "Book what was kept" has left nothing to the old one, no document is
  said to be in it, and no other entry stands on or before the new day.

## A foreign debt whose payment was taken back late (unreleased, not tested)

- D-2556: a taking back dated on or before the opening balances but entered after
  them has to be booked first; the next payment took the rate of another debt.

## A foreign debt put back after the opening balances (unreleased, not tested)

- D-2510: its next payment takes the rate of the entry that put it back. It was
  refused, or took the rate of another debt in the balances. A debt that stands at
  two rates is refused in words.

## The accounts a settled document used (unreleased, not tested)

- A line that says `as_settled` goes to the account the settled document's newest
  entry used for that role. Two it could be: refused in words. Without an entry
  (left to the opening balances): the account set today.
- Not carried by a daily total to another application.

## A role answered by a module's own record (unreleased, not tested)

- A line whose account a module keeps on its own record, by the line's key, is booked
  there; without an answer it is refused, with the value in the words.

## The books begin once (unreleased, not tested)

- D-2506: the books begin the day after their first set of opening balances. "Book
  what was kept" asks no day any more: it leaves out what those balances hold (of
  their day or before, and entered before that set was booked) and books all else.
  The day a person typed could book a debt a second time, or never.
- A set of another day than the first is refused, with the day in the words; the
  first also where an entry stands on its day or before. A set is taken back on its
  own day only; the day the books begin stays.
- Presses, and sets of opening balances, go one at a time per company.
- The control accounts count what is kept and taken back again, and not what the
  opening balances hold.

## Taken back before it was booked: both entries (unreleased, not tested)

- D-2505: "Book what was kept" books a document that was taken back meanwhile and
  its exact opposite, each on its own day, in the one press. It left both out, and
  whatever the opening balances held of them stayed wrong for ever.
- What is paid off is booked before what pays it, also where the payment is dated
  earlier.

## The account of the VAT in daily totals, without Tax (unreleased, not tested)

- D-2509: where the Tax module isn't there, "Use for" on an account offers one line per
  tax code the received daily totals carry; another code is refused. With Tax the code
  is typed and Tax's list answers, as before.
- A tax code already set for an account counts as known, so one chosen before Tax was
  added, or while it ran, no longer stops another "Use for" or "tax due from".

## The account for exchange differences, asked through purchasing's point (unreleased, not tested)

- `procurement.receipt_booking` answers `exchange_account` too, with the words the
  settings refuse with, so that whoever books a supplier's price need not import
  Accounting (D-2501).

## A journal is booked once, to the kobo (unreleased, not tested)

- D-2475, money: a journal of a file is held where one without an old number stands
  here with the same day, currency and lines (accounts and amounts, any order); the
  row names it. A person fills "Why it is another entry" and it is loaded; the reason
  stays on the journal. A draft holds, and so does one a module or a daily total
  booked. One taken back, and what took it back, hold nothing. Journals that came with
  an old number are known by that, so two equal ones of one file are both loaded.
  Migration ac_0033: that text, and an index that only holds journals without an old
  number.
- D-2493, money: a line of a journal or of an opening set, typed or from a file, is
  exact in its currency or refused; it was kept to a millionth. The company-currency
  amount of a journal by hand, and of the drafts a repeating one makes, is worked out
  to that currency's own places (USD 0.33 at 1500.555: 495.18, was 495.18315), with
  what rounding leaves on the largest line; a line that would be nought is refused.
  What stands stays as it is, and what the modules book is not changed by this.
- D-2492: a daily total or a control figure that is refused says why in the books' own
  words, with its name and number, on the connection's page from the first try. The
  month close, the VAT return and the money check say "was refused: why" where they
  only said that it never came. Needs `RecordRefused` and `refused_records` of
  dotmac-integration.
- D-2491, money: after a restore of its sender a kept total that can't be read is
  listed without an entry, with why, and the job judges all the others. Nothing of its
  group is put right until it can be read or a person says it does not count; after an
  update that reads it, "Book again" books it.

## Another application's daily total says roles of the contract only (unreleased, not tested)

- The month compares the VAT register with the VAT each daily total's entry holds on
  the accounts set for VAT, no longer with what the total's message says (D-2478).
  Where that VAT stands on an account that is not set for VAT now, the row says so.
- A total that can't be read is refused before anything of it is kept: neither its
  entry nor its VAT, and its number is missing (D-2427). With a word this application
  lacks it is still kept whole; if its rest can't be read either, the close names it.
- D-2276: one question before any account is looked up, on every road that books a
  total (the booking, "Book again" with its month button and job, "It is in the
  opening balance", the plan after a restore), asked of the message as it came: only
  roles of that owner in `dotmac-posting-contracts`, exactly one key that chooses the
  account, the needed keys there. Never an account by its code; a cash line that names
  a ledger account by its id needs a rule by that name or a bank account's code.
- D-2277: the owner must be one of the contract, also of a document a line pays off.
- D-2253: a word of the message that the contract here lacks keeps the whole total,
  its VAT too.
- Such a total is kept whole and booked by a person's "Book again", never by the job
  or by being told again. One that stands stays. One refused earlier for a missing
  account goes on as before.
- An unknown role, word or owner is told once to whoever gives roles, the super
  administrators and those who may book it again: this application has to be updated.
- Money checks, "ledger.first_total" (informs): while a connection carries daily
  totals, each role without an account until the first one is booked, and VAT that
  waits because Tax is not installed. Once it is, the job puts that VAT in, once.

## A total stands exactly when it counts (unreleased, not tested)

- MF01: after a restore of the sending application "Take out" and "Book again"
  put a total's whole group right in one save, in the ledger and in the VAT
  register: what is gone comes out by an entry of its own, what is told comes in.
  Exactly that is shown first. "Post the difference" and "Settled by entry" are
  gone.
- "Does it count?" is a person's word against the sender, given for every summed
  total of the sender's day and currency on the same side, a foreign document's own
  total alone, with a reason. It posts nothing, is a line of the money checks until
  it ends, and ends when a new total touches the group.
- A foreign payment whose invoice comes back at another rate has its currency
  difference made again in the same press.
- D-2249: a total that takes a sale back waits for the total that holds the sale,
  also as the first of all, until the sender's list was read to its end. A press
  never books it, or leaves it, without its sale; where a person said that the sale
  doesn't count it is listed and tried no more, a foreign document's too. "Book
  again", the month button and the job ask the same of one refused earlier. A sale
  doesn't go out while a reversal of whatever day stands on it; a number used twice
  is told apart by the documents. One that stands is not said to wait when it is
  told again.
- A press that would split the VAT of a day between the ledger and the register is
  refused, also where the total with the figures is left out, and so is a press whose
  VAT the register doesn't take. A word is judged once its day asks nothing more.
  A word can't leave out the total that holds the VAT of a booked one, which was
  never in the register: that day was not whole before either.
- Before a press on a total that was in doubt is saved, what stands is looked at once
  more, whatever was told: the totals in the books never take a document back more
  often than they sell it, and a day's VAT stands in the ledger as in the register, or
  as far apart as before. Else nothing is saved and the document or the day is named.
  The first is also asked when "Book again", the month button, the job or the first
  booking books a total that takes back: that one stays with what is not booked.
  An old total of another application excuses nothing, nor does one whose content was
  not kept where another total here had said the sale, and a sale that the total named
  for it never held is not taken for one from before these books.
- A total that was only received before a restore, held or refused, is no longer
  taken for one that stood.
- A restored sender that no connection reads any more keeps the filing shut. So does
  a total not in the ledger, refused or not yet looked at, that takes back a sale no
  total that counts says: its VAT is off the register, which never had it. One that
  is only not booked holds nothing. After a
  restore it is listed at once, so that a person can say it does not count.
- The answer shown before a press also says the net per account in the books'
  currency where a rate is not 1, is tied to its receipts and entries, and is taken
  by its own button only. The history names each total by its receipt, and says when
  a person's word on a total ends by itself.
- A closing month reads the totals of a restored sender one by one: one that counts and
  is not booked, one that is booked and doesn't count, and one a person must judge are
  each named with what to press. What went out and was not told since holds nothing. An
  older total is named though a newer one has its number. A person's word on a total
  stays a line of the money checks and doesn't stop the month.
- A month doesn't close until the lists of a restored sender were read, also in books
  without a VAT register; said once, by the daily totals. Once every connection of that
  sender was retired for good, a period that begins after its last control figure and
  after that day is free (D-2362). A total a control figure names is looked for only
  among those told since the restore (D-2361).
- D-2423: after a restore a month closes, and a return is filed, only once each
  connection that still reads the sender has a control figure told since. One of before
  the restore no longer says that a period is complete.
- D-2407: a closing month compares the VAT of each sender's day in the ledger with the
  VAT register and names a day that differs, unless a total of it still waits. One the
  sender told apart closes with a reason. A VAT return doesn't ask this.
- Step `ac_0032`: a receipt keeps whether it counts, who said so, when and why, and
  the number of its own entry; one standing entry per document. It stops, with the
  first ten numbers, on two standing entries of one document, on a standing entry of
  "Post the difference" and on a receipt with a word of the earlier buttons, which
  it turns into nothing. A word without who, when and why is refused.

## The books' page stays whole with accounting switched off (unreleased, not tested)

- The posting settings that belong to no owner are registered with the module,
  not at composing: switching off accounting, integration or numbering stopped
  the next start (`accounting.books` named settings nothing registered).

## The books read Billing's roles without Billing (unreleased, not tested)

- D-2253: the `totals` extra needs `dotmac-posting-contracts`;
  `module_with_totals` gives every owner of it to `accounting.posting_books`.

## Closing a month asks another person, and required checks stop it (unreleased, not tested)

- A connection a person retired frees only periods that begin after its last
  control figure and after the day it was retired, and only where that figure
  reaches its last total.
- A connection replaced by another of the same application, which holds all it
  received and said, is asked by neither the month nor the VAT return.
- A sending connection is asked for the whole period once it has said
  anything, a figure with no total too.
- A total a control figure names and that never came stops the close at once,
  and the VAT return.
- An approval ends when an open difference changes (its check, account,
  currency or amount), not when the words of an unchanged one run on; the
  approver still reads no amount.
- D-2319: the form of whoever presses opens with the reason that was asked.
- A connection with the daily totals on that has sent nothing is asked by a
  month that ends on or after its switch-on.
- D-2245: with `month_close_needs_approval` on, closing, reopening and locking a
  month are asked for and approved by another person in Approvals
  (`accounting_approvals`); the approval is kept with the month's event.
  Without Approvals the setting can't be switched on.
- Daily totals that differ or are missing, and a VAT register that differs from
  the ledger, stop the close and the lock (`month_totals_control`,
  `month_vat_control`: block, or close with a reason).
- An approval is for one asking: it ends when the month is moved again, and the
  reason approved is the one kept. An approval that can't be used is ended by
  asking again. The approver reads which check stands open and how many lines,
  no amounts. A delegate's vote counts as Approvals judges it.
- A received total that is not booked stops the close at once. A connection a
  person retired owes no later control figure. The VAT check compares the
  accounts as they stood at the month's end.

## Fresh books (unreleased, not tested)

- D-2257: accounting without the totals of other applications starts again.
- D-2246: accounting binds its own ledger when composed; the modules that book
  by role give their catalogues at `accounting.posting_books`.

## A kept finding follows its check to Billing (unreleased, not tested)

- ac_0031 renames `money_flows.withholding_not_noted` to
  `billing.withholding_not_noted` in the runs, findings and solved findings: a
  kept finding is neither lost nor shown twice.

## The first booking of a month opens it (unreleased, not tested)

- D-2192: a command that posts declares the month's event; without it the first
  entry, reversal or total of a month the night job had not opened was refused.

## A line that says how to choose its account is booked again (unreleased, not tested)

- D-2173: `with_accounts` left the keys on the line it gave an account, and the
  line refused that: revenue by class, tax by code, a named bank, payroll
  codes and assets by category stopped at every press.

## Month end names foreign balances nobody revalues (unreleased, not tested)

- D-2070: the month page names each asset or liability account that holds a
  balance in another currency and is neither revalued nor marked never. "Use
  for" on the account takes "Never revalued at month end". Setting
  `month_foreign_balances` (warn). Nothing is booked, no upgrade step.

## A total after a restore of its sender is not booked twice (unreleased, not tested)

- D-1806: after a confirmed restore of a sending application, a total made again
  under a new number takes the lost one's place where the amounts are the same;
  other amounts are listed with what is not booked ("Book again" or "Settled by
  entry"). Step `ac_0030` (receipts and control figures keep application and
  mark; no value rewritten).
- A total listed with other amounts is held until a person presses; one that
  carries VAT only is listed too, with "Book again" (its VAT goes to the
  register) and "Settled by entry" (the entry number may be left empty). One
  kept before a second restore is listed, never booked by itself.
- An equal total is not booked again when another of its day came first, when
  the lost one was settled by an entry, when it came by two connections, or when
  it is one document's own total made again. A lost total that was refused and
  never booked is not listed as booked. A return is not filed until a restored
  sender's totals are read to the end.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the repeating-entry buttons Repeat, Resume and Stop. No check, right or amount changes.

## The return figures can be read (unreleased, not tested)

- D-1927: revenue, operating costs, assets, liabilities and equity asked
  `accounting.reports.read`, which nobody declares. They ask
  `accounting.report.read`. Wider: who holds that right reads them.
- A file of them asks `accounting.report.export`, as for the other reports of
  the books.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: the money checks' oldest finding and the month page's lines are dated
  at the company's midnight of their day (was world midnight).

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _open_if_due,
  _reverse_day, _until, exceptions.py, open_day, open_months_job, run_checks.
  In a company ahead of world time, between midnight and one o'clock: a date
  of today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## A dimension can follow records again (unreleased, not tested)

- D-1798: the records are asked on the list road; every kind with a code and a
  name refused the question before.

## A daily total made again is booked once (unreleased, not tested)

D-1801: a sender restored from a backup makes the same total again under another
row id. It is booked under the id of its first telling, so it is not booked a
second time. After a person has confirmed a restore of the sender, a total under
a used number that differs only in its documents' ids is taken as the first and
shows on the exceptions page ("the same amounts, other documents, seen on
<day>"). Anything else under a used number is refused and the refusal says what
differs. One document's own total is compared whole. Database step
`ac_0029_total_amounts` (two nullable columns).

## VAT categories and tax codes are read (unreleased, not tested)

- A tax code typed in the posting rules is known again: it is looked up in
  `tax.code` (D-1799).

## A private list is no dimension value (unreleased, not tested)

- D-1782: a dimension that follows projects takes no leaving list, whose name
  says who is leaving. A value copied earlier stays.

## A journal asked to be voided takes no lines (unreleased, not tested)

- And the void's record names who pressed "Void" as its approval.

## A draft journal is asked to be voided, and another voids it (unreleased, not tested)

- D-1722: where somebody else must approve voiding, "Ask to void" with a reason, then "Void" by another person; "Keep it" takes the asking away. While it stands the journal is not sent in or posted. Asking and "Keep it" work over ticked rows too; "Void" is pressed one journal at a time (D-1763). Setting off: one press, as before. Step `ac_0028_journal_void_asked`.

## A loaded draft journal is voided by taking the load back (unreleased, not tested)

- Only a draft made by hand, never posted or approved. Where somebody else must approve voiding, it is said and not voided.

## A journal by hand takes our number (unreleased, not tested)

- From the series `journal` (`JV`); no form, file or API call gives it. What was typed before is the old number.

## The number a journal had before (unreleased, not tested)

- `old_number`, asked of every file and once among journals that are not void or reversed; a file knows a journal by it. Step `ac_0027_journal_old_number`.

## A journal from a file is complete (unreleased, not tested)

- Two lines or more, debits equal credits, one side per line, an open month (setting `journal_file_month_open`, on) and a stated rate for a foreign currency. A draft typed by hand is as before.

## The late control figure says how far the last one goes (unreleased, not tested)

D-1469: "no control figure since #N" also says the day that row goes up to.

## Statement layout lines (unreleased, not tested)

- Creating or editing a statement line now rejects fields outside the nine
  declared form inputs before accessing the database.

## Book again words the taxes anew (unreleased, not tested)

D-1465: "book again", "in the opening balance" and the not-booked part of an
account's balance read a refused entry as its owner words it today. Needs the
kernel with `booking.worded`.

## Held purchase tax (unreleased, not tested)

- The ledger says whether an account has ever been used, and its name (D-1107).

## A payment waits its turn for the opening documents (unreleased, not tested)

Booking a foreign payment and taking one back take each opening document's turn
first, before an account, a month or a journal (D-1318).

## Money of a month, repairs (unreleased)

- Taking back a second opening word of one payment makes its currency difference again where the first left nothing to make (D-1209; not tested).
- Filing is refused and the month lists it where the sender's VAT hand-over day is another (D-897; not tested).
- A daily total that names an account or a dimension is kept as not booked, not a failed task (D-614, first half; not tested).

## Unreleased

- A payment another application takes back is marked, so a word taken back later makes it no difference again also where none stood (D-1254; not tested).
- The taking back waits its turn for each opening document, so a word taken back at the same moment is over or sees the mark (D-1296; not tested).
- Says an account's code and name to stock's item page (not tested).
- Says to the duty calendar what keeps a period's figures from being complete (not tested).
- A closed month's page shows the lines left open that the reader holds the right of, and counts the rest; before, a holder saw neither (D-948; not tested).
- What was left open at closing is shown line by line only to who holds the right the open month asks; others see how many per kind. Lines kept before are only counted (D-901; step ac_0022; not tested).
- The files a closed month was signed over, and replaced ones, say they are
  held, so no keeping time removes them (D-1076; not tested).
- Return figures: an extra month for corrections in the period must be closed,
  and its days count as covered (not tested).
- Five measures of a closed period: revenue, operating costs, assets,
  liabilities and equity (not tested).

- A role whose account another module's setting names is taken from there and is not offered on the account's page (not tested).
- A sender of control figures whose connection was retired is no longer reported
  as silent (D-664, not tested).
- Says an account's balance in one currency up to a day, and which account a role goes to, for the comparison with banks and providers (D-612; reads only, not tested).
- A role whose account another module's setting names is taken from there and is not offered on the account's page (not tested).
- A repeating entry's day that can't be made waits by name and is told; later days are made. No draft goes into a closed month (A1; not tested).
- "Start again": the days not made are listed and can be made; a retired account is refused with its name; days go by the company's own day (not tested).
- The ledger posts an entry that may post later on the first open day of a closed month. (not tested)
- What takes back something these books hold, with an entry of its own, is always booked on the first open day; what was left to the opening balance and is taken back later is booked the other way round (K1-K3; not tested).
- The account card spending waits on can't be marked as counting as cash.
- Says why an account can't be another module's waiting account.
- The month page says when the year is not closed (setting, warns), and the year's last month is not locked before the closing is in it (not tested).
- A payment on a document left to the opening balance no longer waits for ever; a foreign one is compared with that balance's rate (not tested).
- Closing names repeating entries not made; a reopened month takes a late sale later; a kept sale is not refused for a closed month (W2, W3, P2-P4; not tested).
- What takes back an opening item (an invoice voided, a credit note, one voided again) is booked against what the opening balance stood on, live and when booking what was kept (M1, M2; not tested).
- What takes back something these books hold, with an entry of its own, is always booked on the first open day; what was left to the opening balance and is taken back later is booked the other way round, against the accounts the opening stood on, whatever the chosen day says; what can't be tied to a booked opening balance stays listed (K1-K3; not tested).
- A period is not filed before the sending application's control figure reaches its end with all its totals here (D-842). A total is booked and compared with the tax words it came in under (D-844; ac_0024). Not tested.
- A sending application connected a second time books no total and places no VAT twice: a total is the sender's own, by any connection (D-839). A total with only VAT is not listed as not in the books (D-840). ac_0023; not tested.
- A daily total is identified by its whole content and sender; its VAT has its own outcome and stops the filing until it is in the register (D-606, D-609; ac_0023; not tested). The list of what is not booked has its own code: the app starts.
- "Invoice is in the opening balance" taken back while a payment books on it waits for that payment, and the other way round (D-1080; not tested).
- A payment that takes the opening balance's rate, and a foreign payment without its document, can be shown before it is booked: the history covers their tables (D-1079; not tested).
- "Invoice is in the opening balance" asks the invoice's date and a reason, and is refused where the invoice is or was on "Not booked yet" or kept here, where no booked opening holds that account in that currency, where the payment is not after the opening day, or the invoice is. It can be taken back under "Said to be in the opening balance": a booked payment's currency difference is reversed and made again at the invoice's rate (D-1021; not tested).
- A payment of an invoice that stands only in the opening balance, and never came as a kept order, can be booked: a person says so on "Not booked yet" and it books at that balance's rate (D-610; not tested).
- A payment or bounce dated in a locked month is booked in the first open month; in a closed one it follows the closed-month setting (D-711). One faulty row no longer stops "Book again" (D-710). The year's closing takes no signature away (D-709). Not tested.
- A signature no longer counts once something is posted, dated up to the month's end, after it; a revaluation posted to since is listed again (D-643, D-642; not tested).
- An opening invoice and its payment book in one press (D-672); the year's last month locks only after the earlier ones (D-673); income or cost taken back from before the books goes to retained earnings (D-674); not tested.
- The month page says when the year is not closed (setting, warns), and the year's last month is not locked before the closing is in it (not tested).
- A payment on a document left to the opening balance no longer waits for ever; a foreign one is compared with that balance's rate (not tested).
- What was not booked can be booked again: one or a month by a person, and every 15 minutes by itself (D-641, ac_0022; not tested).
- In a month opened again a member of staff books, takes back and reverses on the day; a job only what waited for the opening (D-640; not tested).
- Closing names repeating entries not made; a reopened month takes a late sale later; a kept sale is not refused for a closed month (W2, W3, P2-P4; not tested).
- A sender of control figures whose connection was retired is no longer reported
  as silent (D-664, not tested).
- A repeating entry's day that can't be made waits by name and is told; later days are made. No draft goes into a closed month (A1; not tested).
- "Start again": the days not made are listed and can be made; a retired account is refused with its name; days go by the company's own day (not tested).
- The ledger posts an entry that may post later on the first open day of a closed month. (not tested)
- What takes back something these books hold, with an entry of its own, is always booked on the first open day; what was left to the opening balance and is taken back later is booked the other way round (K1-K3; not tested).
- The account card spending waits on can't be marked as counting as cash.
- Says why an account can't be another module's waiting account.
- The month page says when the year is not closed (setting, warns), and the year's last month is not locked before the closing is in it (not tested).
- A payment on a document left to the opening balance no longer waits for ever; a foreign one is compared with that balance's rate (not tested).
- Closing names repeating entries not made; a reopened month takes a late sale later; a kept sale is not refused for a closed month (W2, W3, P2-P4; not tested).
- What takes back an opening item (an invoice voided, a credit note, one voided again) is booked against what the opening balance stood on, live and when booking what was kept (M1, M2; not tested).
- What takes back something these books hold, with an entry of its own, is always booked on the first open day; what was left to the opening balance and is taken back later is booked the other way round, against the accounts the opening stood on, whatever the chosen day says; what can't be tied to a booked opening balance stays listed (K1-K3; not tested).
- A payment or bounce dated in a locked month is booked in the first open month; in a closed one it follows the closed-month setting (D-711). One faulty row no longer stops "Book again" (D-710). The year's closing takes no signature away (D-709). Not tested.
- A signature no longer counts once something is posted, dated up to the month's end, after it; a revaluation posted to since is listed again (D-643, D-642; not tested).
- An opening invoice and its payment book in one press (D-672); the year's last month locks only after the earlier ones (D-673); income or cost taken back from before the books goes to retained earnings (D-674); not tested.
- What was not booked can be booked again: one or a month by a person, and every 15 minutes by itself (D-641, ac_0022; not tested).
- In a month opened again a member of staff books, takes back and reverses on the day; a job only what waited for the opening (D-640; not tested).
- The account card spending waits on can't be marked as counting as cash.
- Says why an account can't be another module's waiting account.
- What takes back an opening item (an invoice voided, a credit note, one voided again) is booked against what the opening balance stood on, live and when booking what was kept (M1, M2; not tested).
- What takes back something these books hold, with an entry of its own, is always booked on the first open day; what was left to the opening balance and is taken back later is booked the other way round, against the accounts the opening stood on, whatever the chosen day says; what can't be tied to a booked opening balance stays listed (K1-K3; not tested).
- What takes back something these books hold, with an entry of its own, is always booked on the first open day; what was left to the opening balance and is taken back later is booked the other way round (K1-K3; not tested).
- A company card's ledger account can't be marked as cash, and is revalued at
  month end where it is in another currency (not tested).

- The ledger marks what it books, so that switching it off or taking it out doesn't send earlier bookings again (not tested).
- What is still open also counts draft runs, unsettled payments and running repeats. (not tested)
- Says what of it is still open (not tested).
- Moving an income or spending account takes this year's balance only, and is refused while an earlier year's is still on it (not tested).
- Every record kind says how it ends. (not tested)
- A posting on a retired account is refused with "activate the account first" (not tested).
- A stopped repeating entry can be started again; a time whose draft exists is not made twice (not tested).
- A month remembers what it was asked to check (`ac_0021`): where the asking module is gone it says "not checked", still stops where set to, and a person who may close can stop asking, with a reason (not tested).
- "Stop asking" says it covers all months; a close only adds checks it had not yet remembered (not tested).
- A month remembers what it was asked to check (`ac_0021`): where the asking module is gone it says "not checked", still stops where set to, and a person who may close can stop asking, with a reason (not tested).
- A posting on a retired account is refused with "activate the account first" (not tested).
- A budget approved without a day is refused where it would replace a version meant for later; the first version says the day it was approved (not tested).
- An approved budget counts from a day; a month compares with the version in force on its last day, and the reports name it (not tested).
- Bank booking rules and repeating entries hold their ledger accounts against a move and against retiring, and are named. The move's preview says what moving in mid-year and a budget do. What is left of a spending budget reads as a plus. The charts have money paid ahead, tax to get back and pay owed (not tested)
- A budget line is taken out and put back; a year's budget is approved in numbered versions, and the last one counts (step ac_0020; new right accounting.budget.approve; not tested).
- Every record kind says how it ends. (not tested)
- Moving an income or spending account takes this year's balance only, and is refused while an earlier year's is still on it (not tested).
- An account a bank account books on is not moved; banking says which through `accounting.held_accounts` (not tested).
- A new company starts its chart of accounts from a declared one, on the list of accounts (not tested).
- An account with postings moves to a new one from a day, by an ordinary journal; the old one is retired (not tested).
- Management accounts: "Budget of the whole year" and "Left of the year's budget" (budget less year to date) (not tested).
- Management accounts list a budgeted account with nothing posted (not tested).
- Ready reports: changes in equity, and management accounts (month, year to date, a year before, budget, one department) (not tested).
- Journals can be posted over ticked rows, one save each; one that credits cash is posted on its record (not tested).
- New right `accounting.money_finding.read` (See money findings), administrators at the start (not tested).
- Records only its own commands and jobs write are now defined (no pages, forms, files or new rights) (not tested).
- A taking back of an entry these books hold is always booked, on the first open day where its month is closed; what "From" leaves out is listed document by document (not tested).
- "Book what was kept": the chosen day holds for takings back too; one whose day takes no entry waits by itself (not tested).
- A kept taking back with nothing left to reverse is closed by "Book what was kept"; marking a booking twice at once no longer refuses the second save (not tested).
- What "Book what was kept" left to the opening balance is shown by a check, with number and sum (not tested).
- Kept bookings taken into the books are no longer listed as missing from a daily total (not tested).
- The ledger marks what it books, so that switching it off or taking it out doesn't send earlier bookings again (not tested).
- What is still open also counts draft runs, unsettled payments and running repeats. (not tested)
- Says what of it is still open (not tested).
- A switched-off module is still asked what is open before a month closes (not tested).
- A month is not closed or locked while a module asked about it does not answer;
  the lock asks what the close asks (not tested).
- Answers purchasing's "received but not billed" where it is installed
  (not tested).
- Records say how they end and actions what undoes them (not tested).
- A signature from before a month was opened again no longer counts; the
  month's read right says months only (not tested).
- Files on a month are opened by who may see months AND reads the reports:
  module `accounting_files`, composed where files is. Without it nobody
  downloads them. A percentage line of a statement names both its lines and no
  accounts, on the form and in the database (not tested).
- A statement layout line may show one line as a percentage of another
  (`ac_0019`; not tested).
- A closed month takes its reports as files, which are never taken off;
  "Sign for the reports" keeps who signed which (`ac_0018`, right
  `accounting.period.sign`). Messages "a month was closed / opened again"
  declared, off until `month_tell` is on; then to the roles named for them
  (not tested).

- Ready report: Journal day book (not tested).

- Answers purchasing's "received but not billed" where it is installed
  (not tested).
- A daily total carries its sender's `number` (required): a late document books
  in a further total beside the first (not tested).
- The ledger finds the account of a booking line that names a role, from the
  owner's role catalogue and posting rules, with output tax netted when due at
  issue (`roles.with_accounts`). `connect_ledger` takes the catalogues.
- Another application's daily total is booked by one command per message
  (`book_daily_total`, right `accounting.total.book`). For a closed month it
  waits for reopening, or, by the setting `closed_period_policy` (now `hold`
  by default), is booked in the first open month with its own date; the closing
  record lists what moved in.
- The posting intake is gone: its engine, jobs, day windows, seals, enabling
  and health reports. Its tables stay as history; `ac_0008` refuses to upgrade
  while a row still waits.
- Journals and months have steps and go by commands on the money road (make,
  send in, approve, send back, post, void, reverse; open, close, reopen, lock).
  Outside a command their status does not change: the functions that posted,
  closed or voided directly are no longer exported. New right
  `accounting.period.open`; the job `accounting.open_months` declares it.
  A reopened month takes journals made after the reopening, earlier ones
  approved again since, and bookings refused because it was closed; each keeps
  who reopened it.
- The books' currency is the company's (`display.currency`). Enabling freezes it;
  two different values refuse booking and readiness.

- One person with the right closes, reopens or locks a month, posts, reverses
  and voids: no approval reference is demanded. The setting "Closing a month
  needs an approval reference" asks for one; it is off.
- The ledger takes another currency with the entry's rate, and keeps a refused
  booking that may wait with what is not booked (table `refused_bookings`).
- The ledger port (`ledger.AccountingLedger`, `connect_ledger`): what other
  modules book through. A document's entry is reversed on the document only.
- Definitions of account category, account, fiscal year, journal and journal
  line; step `ac_0007`. Records are audited: whoever changes them is named.
- Journals can be sent in, approved and sent back; a setting asks for a second
  person (off).
- Voiding a draft no longer demands a second person; a setting can (off).
- A month does not close or lock while something of it waits or was refused; the
  refusal lists it. A setting may allow it, and then who did it and what was
  left open is recorded.
- A consequence in another currency is posted with its rate; an entry with other
  content never counts as posted.
- `reports`: trial balance, income statement, balance sheet, cash, the unbooked
  and differences, from posted lines only.

- Lists and record pages of accounts, categories, years with their months and
  journals with their lines come from definitions on the existing tables (no
  forms); trial balance, profit and loss, balance sheet, ledger by account, not
  booked and ledger differences are report pages.

- A month opens by itself when its time comes (setting, on; days before, 0), by
  a daily job or the first posting. A closed month is never opened this way.

Not built: actions of months and journals from the definition (their statuses
are written by `service`, `ledger` and the posting intake). Nothing of this has
been tested.

## 0.1.0a5 — unreleased candidate

- The manifest requires `tenant_settings.v1`, and `ac_0006` verifies it: the
  posting settings are read from the kernel's settings tables. No table changes.
  An assembly must bind the prerequisite.

## 0.1.0a4

- Kernel floor `>=0.1.0a113`: the models declare their audit columns (`dotmac_kernel.audit_columns`).
GAP-7 A1: the posting-intake CONTRACT. No intake engine (A2), no publication.

- Add `posting_contract`: `PostingConsequenceV1` (frozen, strict wire parse,
  unknown fields refused), canonical SHA-256 digest (UTC microsecond instants,
  keys sorted by name, JSON with sorted keys and compact separators), the
  published JSON Schema (draft 2020-12) and its pinned `SCHEMA_DIGEST_V1`
  (`7b7c31ba7752db9a68fac59fed618a58d2efda1cbbea89d426189d5b556fdcf0`), and the
  `PostingIntake` Protocol with `IntakeResult`, `PreviewJournal` and states.
- Add `posting_catalogue`: role catalogue as data, validated registry.
- Add `posting_settings`: `accounting.posting` domain declarations with
  fail-closed defaults, registered by the adopting assembly (not at import).
- Add `posting_config`: `save_posting_rules`, `schedule_output_tax_timing`,
  `withdraw_output_tax_timing` with database-aware validators (role, account
  active/postable/class, wildcard, tax code via the `TaxKeyDirectory` port,
  timing/mapping agreement, deferred-balance guard, future-period-start rule).
- Add `posting_conformance`: pin check, golden vectors with pinned digests,
  broken vectors, payload checks against a producer catalogue.
- Add `ac_0005_posting_intake`: `posting_intake_rows`, `posting_intake_windows`.
  No DELETE; the runtime role gets INSERT and a column-limited UPDATE; evidence
  columns are immutable; `posted`, `no_posting` and `refused` are terminal; a
  row becomes `posted` only against its own POSTED/REVERSED journal (A2 adds one
  arm: an exact-negation row posts against the reversal journal of the identity
  it names). Downgrade
  refuses once any row exists.
- Raise the kernel floor to `>=0.1.0a111`: `resolve_strict` needs a105, and the
  posting intake's `ModuleManifest.jobs` / `dotmac_kernel.jobs.JobSpec` first
  ship in published a111. Release run 49815856670 refused a4 at candidate
  qualification against the a105 floor; nothing was published.
- R1 review fix-up (PR #1225): `amount` is an integer within +/-(2**53 - 1) and
  never zero; `no_posting` carries no lines; the policy-neutral `opening`
  disposition (non-empty clearing-form lines plus an `opening` object, applied by
  the intake under the `opening_items` setting) replaces `opening_carried`; the
  digest is defined as RFC 8785 JCS and `sequence` has a stated comparison rule.
  The rule map is namespaced by key name; catalogue constraints (shared tax-phase
  mapping keys, mandatory `document_issued_on`, wire-valid names);
  `output_tax_timing` never inherits; `validate_payload` never raises and never
  echoes caller field names; `withdraw_output_tax_timing` accepts replacement
  rules; `set_output_tax_timing_baseline` initialises the timing list while the
  tenant has no intake row. ac_0005: `posted` also binds `source_fingerprint`; a
  reconciled window may move to `mismatch`; refusal codes `role_key_mismatch`,
  `negation_mismatch`, `currency_inconsistent`; the downgrade probe runs with
  row security off. R1b: the opening seal leaves the message (`opening = {window_ref,
  admission}`; `OpeningSealSummary` + `record_opening_seal`; waiting reason
  `opening_seal_pending`); a reconciled window moves to `mismatch` on a producer-side
  change too. R1b section 10: `OpeningAdmission.held_release`, `OpeningSealSummary.held_partition_keys`,
  an empty-line exact negation for a `post` that reverses an unprojected predecessor,
  refusal `predecessor_unposted`. `rules_dual_control` is dropped until its mechanism exists.

GAP-7 A2 (same 0.1.0a4): the posting-intake ENGINE. No tag, no publication.

- Add `posting_engine`: `receive` (exactly once per source identity; same
  identity with another digest is a recorded conflict), `retry_due`, `preview`
  (no writes), `intake_status`, `reconcile_window`, `record_opening_seal`,
  `post_in_reopened_period`, and `PostingEngine` (the `PostingIntake` Protocol).
  Ordering per partition by `sequence`; opening items (`carried`/`clearing`,
  seal reconciliation, `held_release`); output-VAT timing per issue date with
  at-issue netting (`transfer_suppressed`); closed-period policy; exact negation
  through `reverse_journal`, including the empty-line form; a v2-posted journal
  under the identical identity is adopted, never re-posted.
- Add `posting_windows`: UTC-day windows with a chained digest (`chain_digest`
  is the producer's reference), reopening on both sides, and the built-in close
  guard: `soft_close_period` and `lock_period` refuse `posting_intake_incomplete`.
- Add `posting_enable`: `set_posting_enabled` (enable guard:
  `source_before_projection_floor` only when an unprojected fact is neither
  seal-covered nor journaled under its identical identity), and
  `set_frozen_posting_setting` (`posting_timezone`, `opening_items`,
  `history_floor`, `functional_currency` frozen after the first intake row).
  The baseline command refuses while any owner is enabled.
- Add `posting_health` (assembly-bound `PostingHealthSink`; observations
  `posting_intake_refused`, `posting_intake_conflict`, `posting_payload_rejected`,
  `posting_window_mismatch`, `posting_opening_seal_mismatch`,
  `posting_fx_unsupported`, `posting_waiting_stale`, `posting_summary_invalid`,
  `posting_row_error`) and `posting_jobs` (JobSpecs
  `posting_intake.retry` every 60 s and `posting_intake.rescan_windows` every
  300 s, `concurrency='single'`, on the manifest).
- Add the `functional_currency` setting (default empty, fail closed).
- R2 fix-up: each row, seal pull and day pull runs in its own savepoint (one bad
  row never stalls the tenant; `posting_row_error`); seal and window counting is
  SQL-first with indexed `opening_window_ref`/`opening_admission` columns, and
  arrival lag is `open`, alarming only when stale; a reversal that arrives before
  its (projected) predecessor waits; enable writes the resolved zone into
  `posting_timezone` and stored rows keep their business date (no display-zone
  fallback); frozen settings are refused while any owner is enabled; disabled
  owners are filtered in SQL and gated on every evaluation path; the jobs are an
  OK no-op when the intake is not adopted or not in use; rescan is round-robin
  and fair across owners; a foreign DRAFT with other lines or a VOID journal under
  an identity is a conflict; the runtime requires a health sink;
  `post_in_reopened_period` is a governed, idempotent command. A producer's
  `document_kind` must be at most 80 characters (the journal source identity
  limit; billing uses `accounting_fact`).
- ac_0005 (additive, unreleased): `posting_opening_seals`,
  `posting_intake_conflicts` (append-only), and the `posted` guard accepts an
  exact-negation row against the reversal journal of the identity it names.
- Contract unchanged: `posting_contract.py`, `SCHEMA_DIGEST_V1` and the goldens
  are exactly as A1 froze them; summaries read through a port or pushed are
  validated (`coerce_seal_summary`, `coerce_window_summary`) and chained with
  A1's `sequence_ordered` and `summary_chain_digest`; a duplicate `sequence` in a
  summary's item set is a mismatch.

- Fixed: `create_fiscal_year` (since a1) and the posting configuration commands
  (enable, frozen settings, the timing baseline, rules) failed as `app_user`,
  because a row lock on `public.tenants` needs UPDATE privilege that the kernel
  grants only to `platform_api`. They now take a transaction-scoped tenant
  advisory lock (`pg_advisory_xact_lock` on a module-namespaced key; a no-op off
  PostgreSQL): exclusive for configuration commands, shared for intake delivery
  (`receive`), so deliveries never block each other but wait for, and are blocked
  by, a configuration change. No grant, migration or contract change. No a3
  caller was affected (ERP v2 loads fiscal years through the owner-run importer).
- Pre-a4 follow-up (version-neutral): a PostgreSQL end-to-end canary of the
  engine as a non-owner role under FORCE RLS (`tests/test_accounting_posting_engine_postgres.py`);
  `ac_0005` (unreleased) gains a partial unique index so two rows can never bind
  the same posted journal and a seal INSERT must be created `open` with an empty
  intake side; the enable guard checks unprojected facts in set-based chunks; the
  enable-time zone freeze accepts only an EXPLICIT tenant display zone (a
  deployment seeds `posting_timezone` with `SetFrozenPostingSetting`; the
  settings-admin default is never frozen silently); `intake_digest` is documented
  as the chain at the last equal-count check.

## 0.1.0a3 — unreleased candidate

- Add `ac_0004_account_maintenance`: the append-only `account_changes` history
  and a database guard on `accounts`. The account `id` and `tenant_id` never
  change; `code`, `kind`, `posting_allowed` and `is_active` change only together
  with a matching history row written in the same transaction (the row is
  stamped with the database transaction id).
- Add governed, idempotent (`execute_once`) commands `recode_account`,
  `update_account_flags`, `retire_account` and `activate_account`
  (`RecodeAccount`, `UpdateAccountFlags`, `RetireAccount`, `ActivateAccount`),
  each recording reason, actor and the full before/after snapshot.
- `recode_account`: new code unique per tenant and, when the caller supplies the
  tenant chart-policy pattern, matching it completely. Posted ledger lines keep
  the `account_code` they were posted under (history); the account is
  identified by `account_id`, which never changes.
- `retire_account` refuses a non-zero posted balance, any draft journal line,
  an active child account, and a positive caller-attested count of open
  subledger items (accounting cannot see sibling modules); it sets the account
  inactive and non-posting. `activate_account` reverses it, posting stays off
  unless requested for a posting account.
- The guard also refuses any change to `category_id`, `normal_balance`,
  `parent_id` and `currency_code`; `update_account_flags` refuses moving a
  posted-to account away from POSTING. Callers must always pass the pinned
  numeric `code_pattern` to `recode_account`.
- Downgrade of ac_0004 refuses once any history row exists.

## 0.1.0a2 — unreleased candidate

- Add `ac_0002_posted_content` without changing the published root migration.
- Freeze both OLD and NEW journal ancestry for source lines and dimension
  assignments, including reparenting; serialize content writes with posting.
- Preserve draft editing and FK cascades. Missing or hidden ancestry refuses
  ordinary writes; nested cascade deletion relies on the parent's draft guard.
- Bound migration lock acquisition, drain predecessor writers, and refuse
  downgrade while non-draft journals or appended ledger evidence exist.
- Add `ac_0003_draft_void` and `void_draft_journal`/`VoidDraftJournal`: a
  governed, idempotent retirement of a never-posted DRAFT journal (reason,
  requester, a distinct approver, approval reference) that appends an immutable
  `JOURNAL_VOID` period event in the same transaction. The database refuses
  DRAFT->VOID without that event and refuses any posting evidence; posted or
  reversed journals can never be voided (reverse only). VOID content stays
  frozen. Downgrade refuses once a voided journal or void event exists (the
  pa_0003/pa_0004 policy). No new tables.
- Fix the creator helpers (`create_account_category`, `create_account`,
  `create_fiscal_year`, `create_fiscal_period`, `create_dimension`,
  `create_dimension_value`) to use the kernel's public `dotmac_kernel.transactions.conflict_savepoint`
  instead of importing `dotmac_kernel.db`, whose
  reference runtime fails inside a composed app ("Could not parse SQLAlchemy
  URL"). Raise the kernel floor from `>=0.1.0a85` to `>=0.1.0a98`, the first kernel
  carrying the public `dotmac_kernel.transactions` (ERP pins a107).
- A void is allowed in any period status (it has no ledger effect), including
  a LOCKED period, so Finance can retire legacy drafts without reopening.
- Add real PostgreSQL canaries for fresh and exact released-predecessor schemas,
  role/RLS enforcement, reversal parity, observed lock races and safe retry.
  Hosted CI evidence is required before acceptance.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32477996764`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Product-first tenant accounting owner extracted from ERP behavior.
- Chart, fiscal-period, dimension, journal, balanced posting, reversal and
  immutable ledger/period evidence contracts.
- Independent `ac` migration lineage in `mod_accounting` with forced RLS.
