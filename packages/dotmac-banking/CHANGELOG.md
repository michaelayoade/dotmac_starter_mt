# Changelog — dotmac-banking

## The need of the key guard is said (unreleased, not run)

- D-2589: bk_0005 uses the kernel's `app_key_guard()`; it and the manifest now say
  `app_key_guard.v1`, so no order of steps can put it before the guard.

## Which of our accounts a payment left is asked by its owner too (unreleased, not tested)

- `account_paid_from` is part of what Banking offers: payables compares a bank's
  reference for each bank account.
- `note_paid_out` takes the bank account itself (`bank_account_id`), as
  `note_received` does; the ledger account is optional, for a company without
  Accounting.

## A company brings in more than one statement file (unreleased, not tested)

- The second statement from a file was refused by the database, for any account
  and month: every file had the same source. The source now names the account and
  the statement's number or period.
- The same statement under another number is refused in words. **Narrowing.**

## What a payment by hand writes here (unreleased, not tested)

- `payment_writes()` names it, for the owner's press that is shown first.

## A statement file is never rounded (unreleased, not tested)

- D-2482: a line or balance with more decimals than the account's currency has
  is refused in the preview, and again when it is loaded. It was rounded.

## Statement lines are matched and statements imported again (unreleased, not tested)

- D-2469: matching a line, the exact matching job and the statement import give
  the amount its currency from the kernel's list. Each ended in an error.

## A source locks before the bank's confirmation (unreleased, not tested)

- `PaymentSource.lock_first`: confirming a line or a file asks it before
  Banking takes its own lock of the item, so the order is the one the source's
  presses take. No check, right or amount changes.

## A caller can lock an entry it will withdraw (unreleased, not tested)

- D-2184: `locks_to_withdraw`; the entry's account is asked by `money_flows`.

## A line the bank says differently is shown (unreleased, not tested)

- A line from the feed said again with another amount, direction, day or words
  is set aside and shown at the connection; the held line and its match stay.

## An opening answers every question (unreleased, not tested)

- The form that offers an account to customers answers all its questions also
  where the account is not found. No check, right or amount changes.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: change ledger account, change account number, tell customers this account and stop, book a transfer, withdraw a cash observation, and the statement-line buttons (match, it is not that, offer again, book by rule, book to an account, not the same, the same). No check, right or amount changes.

## After a restore: what opens an account for bank files (unreleased, not tested)

- D-1901: only statements with both balances count, and a day only if the
  statement was imported after it had ended; the days past the pause are the
  setting `banking.bank_file_days` (5, at least 3); where the backup's time is
  unknown only a person's comparison counts. "Compared with the bank" takes a
  tick: what still waits to go out at the bank was looked at. No database step.

## After a restore: "Compared with the bank" works when pressed (unreleased, not tested)

- D-1795: the action takes the account's id as the kernel hands it; before, every
  press failed.

## After a restore: three days more (unreleased, not tested)

- D-1795: the statements must reach three days past the pause, and money out in
  them is looked at that far; the action's confirm also names files handed to
  the bank and not carried out yet.


## After a restore each account is shut for bank files until compared (unreleased, not tested)

- D-1795: making, finishing and taking a bank file is refused for a company
  account until its statements cover the lost days, end after them and hold no
  unmatched money out in them, or a person says on the account "Compared with
  the bank up to [day]" (right: who makes bank files; in the audit). Every
  restore is asked about. A word said before the restore's pause opens nothing.
  The account's page shows the day. Step `bk_0015` adds
  `bank_accounts.compared_until` and `compared_at`.

## A feed line taken again keeps its first day (unreleased, not tested)

- D-1904: a line already held under its own feed reference, same way and
  amount, a day earlier or later, is passed over, not refused for its day.
  Nothing held changes.



## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: change ledger account, change account number, tell customers this account and stop, book a transfer, withdraw a cash observation, and the statement-line buttons (match, it is not that, offer again, book by rule, book to an account, not the same, the same). No check, right or amount changes.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _all, _day, _section,
  find, suspicious_matches. In a company ahead of world time, between midnight
  and one o'clock: a date of today is taken where it was refused as later than
  today (wider), and what ended yesterday counts as ended (narrower). Stored
  moments and days already stored stay as they are.

## "Match" says why it can't (unreleased, not tested)

- D-1742: a matched line says it is matched already, one with nothing suggested
  says so; "no single clear answer" only where there is something to choose.

## Names asked at the front door (unreleased, not tested)

- Files, imports, forms and document-rendering names come from the owner's
  front door. No behaviour change.

## The file of daily work (unreleased, not tested)

- Its load is `daily`: automations and outside addresses act as if typed.

## What a paying module hands over is at the front door (unreleased, not tested)

- The payment source shapes and the name check's code are given by `dotmac_banking` itself.

## No bank file while a restored database waits (unreleased, not tested)

- D-1628: a file for the bank is not made, finished or taken while outside work
  is paused.

## Pay and bank details out of the history (unreleased, not tested)

- **Narrows:** the history keeps only THAT a bank payment's bank code, and a confirmed account's bank code and end digits changed, by whom and when.
  Older lines are hidden the same way when read; no migration (D-1482).

## The owner of a record ties it (unreleased, not tested)

- D-1371: whoever may change a bank account may tie and untie its feed (not tested).

## A bank payment's day is one that can be (unreleased, not tested)

D-1353: refused for a day still to come, or before the file was made, for one payment and for the file.

## One payment can be marked paid from the page (unreleased, not tested)

D-1353: "The bank paid it" on one payment asks the day and the reference.

## Repairs (unreleased, not tested)

- "Match" and "It is not that" no longer end in an error; the exact job can't
  match what was just turned down; tying a feed again takes up the lines that
  were given up while it was untied.

## One payment can be marked paid from the page (unreleased, not tested)

D-1353: "The bank paid it" on one payment asks the day and the reference.


## A feed can be untied (unreleased, not tested)

- "Untie the bank feed" on a bank account ends the tie, under the right that
  tied it and the integrator's right to correct record links.

## Suggestions turned down (unreleased, not tested)

- What a bank line is suggested to be can be turned down on the line; it is not
  suggested or matched by the job again, until a person offers it again
  (step `bk_0014_turned_down`, one empty column).

## Against the ledger (D-612, unreleased, not tested)

- A bank account's statement is compared with its ledger balance, per ledger account and currency, each cause with its own sum; exceptions and a month item (`banking.month_ledger_differs`, warn). Providers' accounts come in through `banking.compared_balances`.

## Card account lines (unreleased, not tested)

- The account card spending waits on can't be a bank account's ledger account.
- What a company card takes of a tied account follows the card's own rule, so
  fees and older lines can still be booked.
- A line of an account tied to a company card is not booked by hand or by a
  rule, whether or not the link is switched on.
- The ledger account check also lists a card account whose ledger account isn't a liability.
- A card account's line is refused only while a module books it (`card_lines_booked_by`); otherwise it is booked like any other.

## Card statement balances (unreleased, not tested)

- A card account's opening and closing balance are typed as the statement shows them.

## Unreleased

- The comparison names payments without a bank that are of the amount of a line booked here from the line itself, near its day (D-1082; not tested).
- The bank entries partner says a bank account's ledger account and whether a line of it is already matched with something else (D-607; not tested).
- `keep_matches` / `releasing`: a match another record holds is undone only by its holder (not tested).
- Needs kernel 0.1.0a115: its definitions and pages use parts first in that kernel; `conflict_savepoint` comes from `dotmac_kernel.transactions` (not tested).
- A bank account holds our money or what we owe on a company card (`bk_0011`,
  fixed when made). A card account books on a liability that is not cash, and is
  left out of payment files, paying accounts, the accounts customers transfer
  to, transfers out, customers' transfer lines and booking by rule. A card's
  statement file may show spending as plus (not tested).

- What is still open also counts reconciliations waiting. (not tested)
- Unmatched bank lines and bank-file lines with no answer count as still open (not tested).
- Every step says what undoes it. (not tested)
- Records only its own commands write are now defined (no pages, forms, files or new rights; no change history) (not tested).
- A payee and a booking rule can always be switched off: no check or needed field stands in the way (not tested).
- A retired bank is brought back with Use again. (not tested)
- A new account can't be made with the mark or the printed words already set (not tested).
- `locks_to_match`, `locks_to_unmatch` and `ask_private` for callers that note
  money and match in one save (not tested).
- Stopping to offer an account is never refused; when no administrator can be told, its history says so (not tested).
- The number of an account customers are told is not changed until the offer is
  ended; a change no administrator would be told of is refused; the message
  says the last four digits before and after (not tested).
- Accounts customers may transfer to (`bk_0010`): one function
  `accounts_for_customers`, its own right, a reason and history for every change,
  and a message to the right's holders (also when the number of such an account
  changes). The account form no longer sets the mark (not tested).
- Matching without codes refuses a private note the person may not read; one
  hidden line has no figure; a note read by its source's right is written down
  (not tested).
- The matching page shows private notes to who may read them; others see their
  number and one total (not tested).
- Private lines seen only by seeing all are written down (`banking.private_lines.read`)
  on the lists and record pages; the private page, a bank file's download and
  the matching page write theirs too (not tested).
- Records say how they end and actions what undoes them (not tested).
- Booking to a typed account asks the booking-rule right in the command; neither
  it nor a rule reaches an account a module keeps (not tested).
- A line stops when the account number changed after the file was made; showing
  private lines on a file's page writes who, when and which lines (not tested).
- A line is booked to a typed ledger account without a rule (right to change
  booking rules as well as to match); a statement's suggestions name the rules
  that fit, and a person books (nothing books by itself); matches whose
  references differ are listed with the money checks (`suspicious_match_days`,
  60) (not tested).

- The tables written through commands only are closed by the database too
  (`bk_0009`; the app login keeps DELETE on reconciliations for the draft's
  command; not tested).
- A bank file is made as a draft: payments are left out one by one and stay
  ready, then it is finished. It is taken from its own page only, which shows who
  took it before and asks why again. Each line is paid, not paid or unknown by
  itself; unknown stays taken until somebody has looked.
- One bank file for every payment (`banking.payment_sources`): accounts sealed
  into the lines, names checked through the integrator, each payment taken once
  over files and payments by hand, the company account chosen when the file is
  made; lines are said paid or not paid; layouts are made on a page (file kind
  `bank_payments`). New dependency: the integrator. Migration `bk_0006`.
- Reconciliations have their page with approve, refuse, correct and delete (an
  unapproved one only); statements prepare one and book by rules; a line booked
  by a rule is taken back from its match (right `banking.match.take_back`).
  Preparing locks the account and what came after the last approval only.
- The account number is sealed (last four digits kept in the clear); pages make
  and change accounts. Upgrading needs the app key.
- A reconciliation is as of its statement's last day, opens from the one before,
  lists what only one side has, and can be refused or corrected, newest first.
- A line that is perhaps double waits to be confirmed before it is matched.
- Booking rules: book a line to a ledger account and match it, and take it back.
- Money seen elsewhere can be withdrawn on PostgreSQL (the guard refused it).
- Every change to money is a command on the one money road; step
  `bk_0004_money_road`. `import_bank_statement`, `record_cash_observation`,
  `accept_match`, `prepare_reconciliation` and `approve_reconciliation` take the
  request's context and a key. `close_bank_account` and
  `retire_bank_institution` are actions of the record.
- Bank, account, statement with lines, match and transfer are described by
  definitions; the full account number is in no list, export or history.
- A match can be undone until the reconciliation is approved; money that never
  came or went is withdrawn once unmatched; transfers between own accounts book
  through the ledger port and are reversed on the transfer.
- Matched lines are counted under the lock; approval works its figures out again.
- A second person for a reconciliation is a setting, off.
- The same account number may be held in two currencies.

Nothing of this has been run.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32478427812`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

### Added

- Configurable bank-institution and account masters with opaque accounting
  references; no provider or bank-name catalogue is compiled into the package.
- Immutable statement and cash-observation imports with source-version
  deduplication and statement balance validation.
- Data-driven weighted matching, multi-observation allocations, and
  preparer/approver-separated reconciliation snapshots.
- Nine directly tenant-scoped tables with composite identity, forced RLS, and
  real PostgreSQL isolation canaries.

### Deliberate exclusions

- No provider client, credential, polling job, statement format, GL foreign
  key, journal writer, payment decision, or product-specific collection-account
  directory.
