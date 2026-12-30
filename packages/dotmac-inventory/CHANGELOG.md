# Changelog

## Orders and stock, connected by Inventory (unreleased, not tested)

- New link `inventory_procurement` (`purchase_link.py`, D-2501): an application
  of Procurement and Inventory takes stock in, says what the store is short of
  and what is low, without wiring of its own. Moved from the example company,
  same behaviour. With supplier bills that nobody connected to stock, goods
  booked in a ledger are refused.
- What it refuses is said in those words on the page; it read "Internal error".

## Calls the type check could not follow, and presses (unreleased, not tested)

- A function loaded when called says which one it runs, so that the check of presses can read it. No change.

## Requests to a store: what the start check found (unreleased, not tested)

- A request and a material request made from one say "draft" where they are
  made; the two share lists write through the kernel's writer. No behaviour
  changes.
- The three tables between two applications are defined (kept, made only by the
  program). The store's point says who sees what each call gives, and names
  `standing` and `changed_since`.

## Asking another application's store (unreleased, not tested)

J77. A "Request to the store": material, or something to buy, for a visit,
ticket, task or project, with lines from the other application's item list (or,
to buy, one's own words). It moves no stock and buys nothing. Without "read all"
a person sees their own, those of a job of their own (a visit they are on, a
ticket or task assigned to them) and, who approves, those waiting. The store is
chosen from the stores in their copied stock list, never typed. A draft and its
lines are changed only by whose it is, or who sees all. Settings: approval before sending (to buy: on; material: off), usual
store. Offered only while an application's answers are read. Only a
person's press makes one; the asked application makes its own records of what it
receives. Both jobs ask
as staff (D-1862: without it neither did anything). New link:
ticketing (optional). Migration `iv_0019_store_requests`.

Between applications (both flows off): the asking side publishes sent requests
(`store_requests`, read with a key); the asked side makes an ordinary material
request, handed in, or a draft purchase request, with the integrator's pair. An
unknown item, store or unit is refused; one already heard as issued is made a
draft to compare: the list says what was last answered and issued, so a store
put back to an earlier day gives nothing twice by itself. Migration `iv_0020_store_requests_between`.

A request to another application's store is answered per line: what was issued,
what is still to come, serial numbers, expected day and the reason it was
refused. A job there keeps the list `store_request_answers`; here a flow reads it
and a job finishes, refuses or opens the request again. A sent request nobody
has taken after a day (a setting) is shown to the asker and on App health. Step
iv_0021. The request says "Their answer" in words, and each line "Issued
there", "Still to come" and "Serial numbers". Still to come
is what the running orders expect; nothing coming is done, with "8 of 10 came".
The job takes only the requests that can still change.

A visit, ticket, task and project show their "Requests to another store", to who
may read that list.

A held copy (made after this store was put back) answers nothing until a person
settles it: cancel it if it was given out, submit it to give it again. The
asking side keeps what it heard, with its day ("Answer of").

A sent request can be asked back, once, with a reason: "withdrawing" until
answered. A material request with nothing issued is cancelled there; a purchase
request carries the words for the buyers to cancel. Something issued or ordered:
it goes on. Something to buy gets no usual store. Step iv_0022.

## The material request and reservation runs run (unreleased, not tested)

- D-1826: the matching run for material requests, the reservation run and the
  two tasks for sold lines ended in an error (no audience said). They now say the
  staff's; each keeps the one right it declares.

## A printed day is the company's (unreleased, not tested)

- Stock on a day ends at that day's end in world time (a movement is noon world
  time of its document's day); the balance check compares the same way.

## The open days are the company's (unreleased, not tested)

- D-1874: stock on a day is what was held at the company's end of that day (was
  world midnight).

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _all, _approve,
  _confirm, money_checks.py, reports.py. In a company ahead of world time,
  between midnight and one o'clock: a date of today is taken where it was
  refused as later than today (wider), and what ended yesterday counts as
  ended (narrower). Stored moments and days already stored stay as they are.

## Short material is prepared when it arrives; a confirmed transfer is booked (unreleased, not tested)

- D-1692: the matching job prepares the issue of every approved request that is
  still owed and can now be given, whichever road brought the stock, and says
  there that a cancelled one has its stock again. Two at once prepare one issue:
  the request is locked and read again.
- D-1693: a transfer prepared from a material request (to a van or another store)
  is confirmed and booked after the set hours like an issue. A changed
  destination sends it back to a person.

## Writes by field name name their record (unreleased, not tested)

Loops of `setattr` become the kernel's `write_fields`, which names the record and
never writes its status. Nothing else changes.

## Data that holds no money says so (unreleased, not tested)

- D-1717: the count sheet.

## Who asked takes a material request back (unreleased, not tested)

D-1766: "Take back" on a draft or submitted request, for who asked for it only.

## A material request shows its visit's number (unreleased, not tested)

D-1761: on the list and the page, not only in a file.


## Data that holds no money says so (unreleased, not tested)

- D-1717: the count sheet.

## An answer shown first can be confirmed (unreleased, not tested)

- D-1475: Group accounts, moving a group and moving an item can be confirmed.
## A quote can name an item kept in stock (unreleased, not tested)

D-1491: inventory offers its active stocked items, by name and code only, to whoever writes a quote; the sale then holds what was sold.

## Pieces that are not coming back are seen (unreleased, not tested)

D-1348: the serial numbers have a filter "Not coming back" and, for who may read costs, "Cost when it went out".

## A record's movement is made on the record (unreleased, not tested)

D-1338, D-1344: a movement another module's record makes runs on that record's ground (`with_record`); Book and Reverse by hand keep their rights. `price` takes `ground=`; `after_reversal` needs one.

## A count's difference is said only to who may see costs (unreleased, not tested)

D-1351: without `inventory.cost.read` the refusal says "The count differs too
much: approve it first."

## Jobs of the other application (unreleased, not tested)

- A material request may name a job of the other application (D-1361). Migration `iv_0018_other_work`.


## Unreleased

- Goods going back: the credit cancelled between the document and the stock is checked for having been done, or nothing is saved (D-1445; not tested).
- The job that marks another application's stock as last known is the module's own, asking the new point `inventory.other_stock_sources` (not tested).
- An item group may name stock, cost of goods and count and correction accounts; booking takes the item's, else its group's (and the groups above), else the company's. The item page says which applies and from where. Received not billed and stock difference stay one per company. Migration `iv_0016_group_accounts` (not tested).
- A lost piece can come back and one sent back can be repaired; an issue whose piece is no longer out cannot be undone. A device used on the visit of another line of the same order delivers its own line.
- A serial number is stored and compared in one form (capitals, trimmed). Thrown-away, lost and sent-back pieces are never handed out again. A broken piece can be recorded as sent back to the supplier.
- A sold item handed out from other stock (a technician's own, on a visit) delivers its order line and lets go of the store's hold; returning it opens the line again (iv_0014).
- A confirmed issue dated ahead waits for its day. One the books refuse keeps why (iv_0013): shown on the draft and on its request, and sent to whoever confirmed it where notices are composed.
- D-898: an item's own stock account, its group and a group's parent are not changed while stock value would move to another account, except by an action that first says how much stays (not tested).
- A movement line keeps the "received, not yet billed" account of its delivery, for returns and price differences (iv_0016; not tested).
- D-846: filling in or changing a ledger account on an item, a group or the company also needs accounting's `accounting.settings.manage`, where accounting is composed (not tested).
- D-845: a group's accounts are chosen with "Choose ledger accounts", which shows the stock value staying on the old account before the press; the file and the API refuse a new stock account for a group that holds stock. Nothing is moved (not tested).
- An item group may name stock, cost of goods and count and correction accounts; booking takes the item's, else its group's (and the groups above), else the company's. The item page says which applies and from where. Received not billed and stock difference stay one per company. Migration `iv_0016_group_accounts` (not tested).
- An item of another application's stock can be marked "For field work"
  (`iv_0017`, not tested); the mark is kept when the list is read again.
- Items, the free quantity per place and the free serials can be read by another
  application through the integrator (never cost or who holds a place), and an
  application whose flow applies `other_stock.take` shows them read only (iv_0015, not
  tested). Stock of a connection that is off or replaced is shown as last known.
- Says how its records end and how its steps are undone, for the register (not
  tested).
- A transfer can be made in two steps where the stock settings name a store for goods on the way: "Send" books it into that store and drafts the arrival; "Receive the rest" drafts what has not arrived, "Lost on the way" drafts the correction that writes it off.
- An inactive item with stock left still holds its accounts (not tested).
- Says which ledger accounts stock books on, so accounting doesn't move or retire one in use (not tested).
- A two-step transfer keeps typed serial and lot numbers on its arrival, rest
  and loss (not tested).
- Settings, both off: a count approved by somebody other than who counted; a
  request's issue that a person confirmed, booked after the set hours on that
  day (iv_0012). A cancelled prepared issue is not prepared again.

- A material request that cannot be marked issued or open for want of a compulsory field no longer holds back the others; a job tries it again.

## Unreleased

- A sent transfer of which something arrived or was lost is not reversed; reversing it cancels its draft arrival, and nothing is booked against a reversed one. Changing the store for goods on the way strands nothing.
- A transfer can be made in two steps where a store is chosen to hold goods on the way (on the store's page): "Send" books it into that store and drafts the arrival; "Receive the rest" drafts what has not arrived, "Lost on the way" drafts the correction that writes it off.
- Says how its records end and how its steps are undone, for the register (not
  tested).
- A transfer can be made in two steps where the stock settings name a store for goods on the way: "Send" books it into that store and drafts the arrival; "Receive the rest" drafts what has not arrived, "Lost on the way" drafts the correction that writes it off.
- A material request has "Return to store": a draft return for each of its issues that has not all come back, and each line shows how much was given back.
- A count sheet: what to count at each warehouse, without what should be there
  (not tested).
- A count whose difference is above an amount can need approval before it is
  booked (settings, off). Migration `iv_0010_count_approval` (not tested).
- Answers purchasing's "received but not billed" where it is installed
  (not tested).
- A stock place may name its holder (staff member, installer or vehicle), one
  place each; `holding.place_of` and `holding.held`. iv_0009.
- Report: stock value on a day, from the movements. record_valuation_snapshot is
  removed; its table is kept.
- Goods sent back: received-not-billed gets what the credit takes off, the rest is
  price difference.
- A piece found broken does not go into stock: known by its number and place, no
  quantity, no value, until it is repaired or thrown away.
- Month end lists what is still open here; warn or block is a setting.
- A movement of kind "price" changes value only; made and reversed with its bill.
- "What's short: ask to buy" on an approved material request.
- A request keeps who asked; approvers are told, the asker hears the answer.
- A returned device takes its cost away again; taking pieces back is a
  setting, off.

- A piece that comes back is taken in by its serial number with a condition
  (the company's list); a condition that is not free holds it out of free stock
  until it is checked. Return to store works for serial numbers.
- The old stock writers (create, receive, issue, adjust, transfer, rebuild) are gone: stock moves by stock documents only. Differences between balances, lots, holds and movements are reported by the money checks.
- A count takes what is missing although it is held: the hold goes to short, and the order says so until a person asks again.
- A setting lets a sold line's hold lapse after so many days (0: never); the seller is told.
- Quarantined stock is free nowhere: one place says what is free, and holds, issues, transfers and reports ask it.
- A hold may leave the lot open; it is chosen at handing out. The count sheet has a line for each lot, and each piece found is scanned: what is not scanned is written off, what is new is taken in.
- A lot is quarantined with a reason and released; a default warehouse; the stock held for orders is a list with its expiry.
- Ready-made reports: stock value and age by warehouse, movements by month, the stock day book.
- Visits and projects show their material requests and offer a new one. A sales line counts as started once a delivery is prepared or goods are out.
- "Start a count" on a warehouse makes a draft count of everything in it (lot and
  serial items are added by hand); each line shows its difference before booking.
  (not tested)
- Lines sold for a kept item are noted once, reserved by a job as stock allows,
  handed out by an ordinary issue and reported to the order as open or done;
  being short stops nothing. A request can be delivered to another store (a
  transfer; required for a visit). What a project got from stock is its cost.
  (not tested)
- Stock on hand as a list and on the item and warehouse; stock levels per item
  and warehouse with a low list, a daily check and one notice per shortage.
  Material requests: ask, approve, a draft issue made when stock allows and
  booked by the store, returns that name the issue line. A returned issue is
  booked against cost. (not tested)
- A reversal that would leave value without pieces books it to the stock
  difference account in the same save (`reverse_movement`); refused only when
  none is set.
- Lots are listed; a movement line can choose a lot and a serial number.
- A movement's number is given; only a draft movement can be changed.
- An item's unit is one of the units, once any exist.
- Stock movements (receipt, issue, transfer, count, correction) with lines,
  statuses and reversal: the one road that changes a quantity; booked in the
  same save.
- Units, places in a warehouse, posting accounts; items, warehouses and serial
  numbers on pages, API and import. Below zero only where a warehouse says so.
- One lot has one cost for methods that use it.

## 0.3.0a1 — Unreleased

- **Breaking:** `reserve_stock`, `cancel_reservation` and `expire_reservations`
  are gone. Run `RESERVE_STOCK`, `CANCEL_RESERVATION` and `EXPIRE_RESERVATION`
  with `dotmac_kernel.commands.run_command`; `due_reservations` gives the ids to
  expire one by one. `ReservationCreate` has no `actor_ref` (the person comes
  from the session) and gains `demand_source`.
- A reference is taken while a reservation is live; after cancelling or expiry it
  can be reserved again (`iv_0002_reservation_live_rule`).
- Right `inventory.reservation.manage`; three audit actions.
- Inventory errors are kernel errors and are answered with a status and a `code`:
  400 `bad_request` (`InventoryError`, `TraceabilityRequired`; before, unhandled),
  404 `not_found` (`InventoryNotFound`), 409 `conflict` (`InventoryConflict`,
  `InsufficientStock`, `SerialUnavailable`, `ReservationConflict`). The commands
  also answer 409 `effect_differs`, `request_differs`, `record_changed` or
  `wrong_state`, and 403 `forbidden`.

## 0.2.0a1 — Unreleased

- Rebuild quantity, value and reservation totals with a private Rust batch and
  statically bundled libmpdec 4.0.1. Preserve sequential Decimal rounding,
  context flags, traps and Python service authority.
- Source archives include pinned Rust/C inputs and the upstream BSD license.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32481134625`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_inventory` lineage.
- Adds SKU, warehouse, stock-balance, movement, reservation, lot, serial, and
  valuation persistence.
- Adds flush-only receipt, issue, transfer, adjustment, reservation,
  reconciliation, and valuation writers plus pure
  WAC/FIFO/lower-of-cost-and-NRV calculations.
- Exposes `versions_dir()` as the public installed-lineage locator.
