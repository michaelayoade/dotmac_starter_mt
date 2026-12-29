# Changelog — dotmac-assets

## The step waits for its last need alone (unreleased, not run)

- D-2607: as_0002 named needs that another of its needs already implies, and an
  upgrade could break off on it. It still asks the database for all of them, and
  the same steps come before it. Corrected in place: never released.

## The sale account answers the ledger's new question (unreleased, not tested)

- Behaviour unchanged: what the kernel's `RoleAccount` gives besides is not used.

## Asset states read as their stored word (unreleased, not tested)

- D-2470: an asset's state in a text or a comparison was "AssetState.IN_SERVICE".
  A sale agreed could not be invoiced, a booked sale was listed as wrong, and
  month close showed no write-off that was still to book. Stored words don't change.

## The sale invoice point says what it does (unreleased, not tested)

- The billing partner offers `accounts`, `accounts_named`, `accounts_find` and
  `accounts_more` as calls of its own. No behaviour changes.

## Old vehicle positions go on their day with a link off (unreleased, not tested)

- D-1220: deleting is its own hourly job, "forget_vehicle_positions", which no
  switch holds back and which never asks the tracker. A legal hold still stops
  it.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the form of 'Make the sale invoice' opens (it asked the record id for a row). No check, right or amount changes.
- D-1953: the list, page and every button of asset disposals work again once
  one exists (the sale invoice's opening now answers all three questions).

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: complete_maintenance.
  In a company ahead of world time, between midnight and one o'clock: a date
  of today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: _further_books,
  _lower, _open_running, charge, corrected, cost_since, record_cost,
  take_terms, year_charge. Only new figures; none already agreed, stored or
  posted changes.

## A job's step says where it is taken (unreleased, not tested)

- A book's own Close and Open again say so (`inside=`, D-1789). No right given, no road opened.

## A step taken inside another command (unreleased, not tested)

- `withdraw` says where it is taken (`inside=`); no behaviour change.

## What a leaver still holds, said by assets (unreleased, not tested)

- The `people_assets` link is assets' own now: same code, right and sentences.

## Taken back, in what condition (unreleased, not tested)

- "Take back" asks the condition it came back in, if wanted (D-1450).

## "Put in use" asks the day (unreleased, not tested)

D-1365: "In use since", today filled in; the same limits for "Hand out" when it brings the asset into use; setting "Months back an asset may be put in use" (12). The API body of `put_in_use` needs `on`.

## A booking of one's own (unreleased, not tested)

D-1405: a setting, "Somebody else approves a vehicle booking", off at the start; a booking waiting for a decision shows under what waits.

## The sale invoice draft goes by the disposal's right (unreleased, not tested)

D-1346: who books disposals makes it; `billing.invoice.draft` is no longer asked.

## Unreleased

- An asset back in use keeps every month it is owed: a month is left out only where it stood still the whole of it in a status the company doesn't write off. Before, "Put in use", "Mark repaired" and "Hand out" dropped months not yet booked, and a finished or cancelled maintenance charged months the company doesn't write off. Every change of status says from and to; reversing a run takes back only what it moved (D-1375, D-1421, F-423; not tested).

- A book is closed and opened again by a step the source says (not tested).

- A vehicle's first position read asks a span of one second and is no longer refused (D-1384, not tested).
- A told book that was assessed keeps the assessed cost whatever a later bill says; taking a revaluation back no longer fails (D-906, D-907, not tested).
- A book told to count less keeps the said amount, at most what was paid, whatever a later bill says (as_0022, not tested).
- Each year of a yearly write-off is its own line for tax; figures are confirmed by an action and lapse with any later term change; a yearly term needs a share; a further book stops at nought on a cheaper bill (as_0021, not tested).
- An assessment may say the value in use; a loss counts the higher of the two (as_0020, not tested).
- No "Cancel" of a sale while its invoice draft is open and billing can withdraw it; a withdrawn draft is none (not tested).
- An asset that was running before is opened by import with cost, written off so far and date, and confirmed by one person; assets posts nothing, the accounting opening balances hold the amounts (as_0019, not tested).
- A further kind of book may be written off by the year: first-year share, yearly share (of cost, cost less the first share, or what is left), a sum that stays, first year by months, whether the year of disposal counts; confirmed by whom and when. A further book may count less cost than was paid (as_0018, not tested).
- Each action declares what it writes, and locks that plus what it reads under lock (not tested).
- Vehicle positions driven while the tracking connection was paused are neither asked for nor kept (D-1177, not tested).
- A retired book term no longer rewrites or reopens a book at a change of category; the book keeps its months and rest value (D-1085, not tested).
- A book term can be retired and brought back; a retired one opens no new book, and books it opened keep it (`as_0018`, not tested).
- Every module of the package imports alone: it imports the modules that declare the kinds it links to; no load cycle between the invoice draft and its issuing (not tested).
- Vehicle positions from before reading was last switched or the module came back are neither asked for nor kept, and a switch off holds for the rest of a run (D-1069, not tested).
- With values off, recording a cost, a write-off run, an assessment and an opening are not offered (not tested).
- A setting switches values off (only with nothing on the books): a purchase makes the asset without a book, and approving a disposal retires it (not tested).
- The day a record takes, and the month the write-off job runs, is the company's (not tested).
- A voided sale invoice reads as void; no cancel while it stands; cancelled and reversed disposals with a standing invoice are listed; a typed invoice number is read like a drafted one (not tested).
- A sale's invoice draft is made from its disposal, where billing runs; booking takes what was issued; the sale account stands at nought (money checks). Out of service is written off too (as_0017, not tested).
- Write-off while in store, faulty or in repair is a choice each, on at the start; while out of service, off at the start. Replaces the typed list of statuses (not tested).

- Vehicle positions from one tracking connection (assets_tracking, off at the start): position, distance today and trips on the vehicle page, own right, retention setting (as_0010).

- Hand-outs the person answers: I have it, or not received (as_0010).

- A disposed asset holds no ledger account (not tested).
- Says which ledger accounts fixed assets books on, so accounting doesn't move or retire one in use (not tested).
- The written-off total adds impairment under the impairment account; value figures take the currency's own decimals.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32481303479`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Says how its records end and how its steps are undone, for the register (not
  tested).
- An asset count shows itself against the books: how many were found, different, missing or not counted yet, and what each group is carried at (for who reads write-offs).
- A disposal's requester may approve it unless `second_person.disposal` is on;
  `transition_disposal` is removed (not tested).
- Vehicle incidents and vehicle bookings, with a planning page for the
  bookings. as_0009 (not tested).
- Adds the tenant-only `mod_assets` lineage for durable asset identity,
  assignments, maintenance, disposal, and append-only lifecycle evidence.
- Ports ERP's fixed-asset and vehicle lifecycle behavior behind typed,
  product-neutral commands with expected-state and relationship guards.
- Separates physical lifecycle from depreciation/revaluation/GL, inventory
  parts, positioning observations, and vehicle-specific operations.
- Prevents concurrent active custody, self-approval of disposal, disposal with
  unresolved custody or maintenance, and mutation of lifecycle history.
