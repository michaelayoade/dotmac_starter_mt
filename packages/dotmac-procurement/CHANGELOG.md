# dotmac-procurement changelog

## Who answers what is asked of stock (unreleased, not tested)

- Two givers for one of stock's questions refuse the start. New
  `bind_stock_account`: the account goods are received on where nobody knows the
  bills. `require_bound` names what is not connected to stock where stock is
  installed (D-2501).

## A return is not cancelled after a dearer bill (unreleased, not tested)

- D-2116: where a bill that came after the goods left holds them at another
  price, cancelling the return is refused: accept them as a new delivery. The
  order's earlier prices since the goods left are asked too, and the refusal
  says what to do where the order is closed.

## A bill booked while the goods are accepted (unreleased, not tested)

- Accepting a delivery works out its stock lines, accounts and asset numbers
  again under the locks. If a bill or another delivery was saved meanwhile:
  "The records changed. Try again." (D-2067).
- Taking a delivery back asks for bills that name it under the locks too: a
  bill booked meanwhile refuses it (D-2068). The page says so before the press.

## What the store is let see of the buying (unreleased, not tested)

- `inventory.purchase_drafts` says which fields of a purchase request and its
  orders the store's answer carries. It gives nobody a right.

## A draft purchase request from another application's store request (unreleased, not tested)

What another application asks to be bought arrives as a draft purchase request,
with its project where the two are paired (`inventory.purchase_drafts`).

What the other application says later (asked back, sent again with other lines)
stands in "The other application says", in the list, never in the justification
an approver signs. Same step, `pc_0017_request_project`.

A purchase request may be cancelled once none of its orders is still running
(all received, closed or cancelled): that ends what was left off them.

`inventory.purchase_drafts` also says what the running orders of a request still
expect, and whether anything of it changed since a moment.

## A purchase request may name a project (unreleased, not tested)

The order made from it, and the request for quotes, take the project unless
they name one of their own, so the purchase counts for the project and is told
with its orders. Migration `pc_0017_request_project`.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _all, _approve,
  members_on. In a company ahead of world time, between midnight and one
  o'clock: a date of today is taken where it was refused as later than today
  (wider), and what ended yesterday counts as ended (narrower). Stored moments
  and days already stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: _asset_entry,
  _choose, _credit_prices, _fix_rate, _stock_lines, totals, weighted_score.
  Only new figures; none already agreed, stored or posted changes.

## The load of orders says what no file brings (unreleased, not tested)

- Contracts are entered with what is left of their value; old supplier advances separately.

## A loaded draft order is cancelled by taking the load back (unreleased, not tested)

- Only a draft that no bill, advance or contractor's paper stands on.

## An order from a file brings only its open rest (unreleased, not tested)

- An empty "received before" or "billed before" is refused (0 where nothing). The order's words say that no tax is given for the rest of a partly received line, and that contract value and old advances are entered separately.
- A file says per line what was ordered, received before and billed before; the line orders the rest and the three stand in words on the order (`old_order_figures`). Refused: received and billed differ, nothing left, a partly received line with a tax amount. Setting `order_file_received_before` (on).

## The number an order had before (unreleased, not tested)

- `old_number`, asked of every file with the supplier and once among that supplier's orders that are not cancelled; a file knows an order by both and groups its lines by them. Step `pc_0018_order_old_number`.

## Bills ask their orders (unreleased, not tested)

- What a bill is met with says the order's state, and the orders are locked before their lines (D-1688).
- **Narrows:** an order with a bill waiting or booked, an advance not given back or a contractor's paper on it is not cancelled; they are named and taken back first (D-1689).

## A stopped supplier is no new contractor (unreleased, not tested)

D-1750: refused on a project that newly names them. One already named stays.

## A contracted supplier can be chosen by name (unreleased, not tested)

D-1750, widens access: the name, and nothing else, of the supplier of a running
contract is offered to staff who see the persons list.

## What is left over after quotes can be ended (unreleased, not tested)

D-1754: "Cancel" also for a "sourced" request. Refused only while a quote
request is open or an order is still coming.

## "Authorise budget" can be pressed (unreleased, not tested)

D-1741: the press records who, when and itself for what was sent; still
optional. Refused on one's own request where Approvals turns own approval of
purchase requests off. "Sourcing published" and "Sourcing cancelled" are offered
to nobody: the sourcing event moves them.

## Who of the contractors may be planned a visit (unreleased, not tested)

D-1617: gives `work_orders.outside_installers`: a person with a running contract of their own, or an active person of a supplier with one, not stopped or switched off, with a live contractor sign-in.

## A private list is no project of a purchase there (unreleased, not tested)

- The project another application names is asked of projects. A leaving list is not found: a
  new order under one is not kept, and a row that named one loses its number and name when
  the order is next told (D-1783).

## Letting a vendor's person in (unreleased, not tested)

"Invite to the portal" and "Take back the question" on a vendor's person, under the new right
`procurement.vendor_person.sign_in`; the address's owner is asked first. A vendor's contact that ends ends their
place at that vendor. The project of a quote request and an order
says that the vendor reads its name.

## Document rendering is used by its front door (unreleased, not tested)

- What this module takes from document rendering comes from `dotmac_document_rendering` itself.

## Template Studio is used by its front door (unreleased, not tested)

- What this module takes from Template Studio comes from `dotmac_template_studio` itself.


## Bills ask their orders (unreleased, not tested)

- At the front door: `order_standing_facts`, `orders_in_status`, `order_suppliers`, `order_line_ids` and `ORDER_TABLES`, for a module that asks about orders without their tables.
- What a bill is met with says the order's state, and the orders are locked before their lines (D-1688).
- **Narrows:** an order with a bill waiting or booked, an advance not given back or a contractor's paper on it is not cancelled; they are named and taken back first (D-1689).

## Purchasing between applications (unreleased, not tested)

J77, D-1424. A list `purchase_orders` for the application whose project an order
is for (number, state, ordered and expected day, its own project id; no
supplier, price, amount or line), from approval on, read with a key. An
application that composes `with_their_purchasing` keeps the other application's
purchases read only. Purchase requests are not sent: they carry no project.
A key reads only what is told under the application it names; a key made on
the keys page names none yet (D-1502), so until then the list reads empty.
Migration `pc_0015_between_apps`.


## Document rendering is used by its front door (unreleased, not tested)

- What this module takes from document rendering comes from `dotmac_document_rendering` itself.

## Template Studio is used by its front door (unreleased, not tested)

- What this module takes from Template Studio comes from `dotmac_template_studio` itself.

## A refusal carries its code again (unreleased, not tested)

`Refused` takes the kernel refusal first: the Python error before it left `code`
and `refusal` unset, so the answer by API was a fault.

## Refusals are said (unreleased, not tested)

- Approvals present but not connected is said in a plain sentence; how to connect it goes to the log.
- D-1330: what a purchase request, order or quote request can't be filled from is said on the page; `Refused` is in the contracts.
- D-1332: sending back goods that are not approved says "Approve it first."
- D-1333: choosing a quote while the request is open says to close it first.
- D-1342: every refusal written for a person (receipts, returns, change orders, orders, projects, suppliers) is `Refused` and is said; `ContractError` alone is left to a fault in the caller.

## Sending back needs no right of Stock's (unreleased, not tested)

D-1338: accept, reverse, send back and undoing a return ask the document's right only; the stock follows on the ground `procurement.document`.


## The vendor's "Hand in an invoice" and "Ask an advance" (unreleased, not tested)

Two presses on their own order, carried out by payables; not offered without it.

## Work asked of vendors (unreleased, not tested)

- A change order that can't be approved as asked says "refuse it and make
  another change": it has no "Send back" (D-817, not tested).

- D-944, D-945: a cost billed before its delivery keeps out of "received, not yet billed"; a goods bill booked as a cost is not read as that account, and a delivery only partly billed there is refused (not tested).
- A return, its asset entry and the received-not-billed report use the account the delivery was booked on; a receipt after its bill takes the bill's (not tested).
- D-847: a receipt line keeps the "received, not yet billed" account it was booked on (pc_0014), so that its bill clears that account after the company names another (not tested).
- D-637: an order and each of its lines name a project, chosen from those still open (pc_0013); costs and material requests follow it (not tested).
- An asset with no cost in the register (values off) can go back to the supplier (not tested).
- An asset with no cost in the register (values off) can go back to the supplier (not tested).
- D-637: an order and each of its lines name a project, chosen from those still open (pc_0013); costs and material requests follow it (not tested).
- Says how its records end and how its steps are undone, for the register (not
  tested).
- A quote round set aside no longer counts in who may approve the choice (not tested).
- "Choose again" keeps the earlier choice of quote as an earlier round (`pc_0011`); it removed it before, which the database refuses.
- Suppliers: under "refuse" a choice in a quote round is refused at once; a
  contract's open orders are shown; the contract is part of what approvers
  decide, the guard on sent orders and the printed order; no currency without
  a value.

- Approval and contract rules are asked at approving and at raising an order;
  approvals name item categories; contract value off, warn or refuse (not tested).
- Supplier approvals (with proofs that end by themselves) and supplier contracts;
  an order may name an active contract; a setting may ask for an approved
  supplier (off at the start); reminders where the templates module is (not tested).
- A quote round set aside no longer counts in who may approve the choice (not tested).
- "Choose again" keeps the earlier choice of quote as an earlier round (`pc_0011`); it removed it before, which the database refuses.
- Says how its records end and how its steps are undone, for the register (not
  tested).
- A sent return shows what of it the order still waits to receive again.
- A return to a supplier can be approved before it is sent (a setting, off).
  Migration `pc_0010_return_approval` (not tested).
- A vendor asks for material from their order of a project; staff release or
  refuse it. pc_0009.
- Report "Received but not billed", also by supplier; bills, stock and the books
  answer at `procurement.receipt_booking` (not tested).
- Quote requests with lines, the vendors asked, their quotes, a comparison, one
  chosen with a reason, the choice approved and a draft purchase order made of
  it (`pc_0003`). Staff only: no vendor sees anything yet.
- Fixed: scoring quotes stopped on a name used twice (`complete_evaluation`).
- Vendors' accepted work counts in a project's cost.
- Vendor portal (installer sign-in): requests asked, own quotes (prepare, price,
  send in, take back), own orders and accepted work. Nothing until a person is
  ticked for the portal; a vendor can be withdrawn from a request.
- No quote amount in history or the audit log; what was sent is shown with the
  request once quotes are open. Own vendor: a purchase order and its change
  can't be approved either.
- Quotes stay closed until the request stops taking them (a setting, on); a
  quote is taken back and sent again until closing, by the server's clock.
- Who belongs to a vendor is said under a right nobody holds at first; whoever
  belongs to one can't choose, approve or accept its work.

## Unreleased

- Needs kernel 0.1.0a115: its definitions and pages use parts first in that kernel; `conflict_savepoint` comes from `dotmac_kernel.transactions` (not tested).
- Ending or completing a supplier contract shows what of ours they still have (a contribution point). A contractor asking for material is told to the store, and the answer to them.
- Buying for low stock takes off what is already ordered and not in.
- Reports: goods still to come, and on order by supplier.
- A return's rate part is booked with its own send and reverse.
- A purchase request may name a low stock level and takes its line from it
  (ports.bind_level_short, setting low_stock_order_percent). pc_0008.
- Staff add files on the record's page (bills; orders, receipts and returns).
- bind_credit: uncredit(ctx, return_number, right) returns the commands run with
  the reversal.
- Removed: create_requisition, revise_requisition, create_sourcing_event,
  invite_supplier, receive_bid and close_sourcing_event; forms and the record's
  steps do these.
- A foreign return's rate difference goes to exchange difference.
- A chosen quote above the request's estimate is no longer refused: it is asked
  as above the estimate, with both amounts. A shortage request takes the last
  purchase price as its estimate.
- A delivery in another currency is accepted at its day's exchange rate (or a
  typed one with why); stock and assets take it in company money.
- Removed: publish_sourcing_event, cancel_sourcing_event, revise_purchase_order and
  revise_sourcing_event; the record's own steps and forms do these.
- A quote request may name a purchase request: its lines are asked for, the
  request shows as being sourced, and the chosen quote becomes its order. Quote
  lines name a stock item and an asset category.
- Goods billed before delivery come in at the billed price, one stock line for each price.
- Month end lists what is still open here; warn or block is a setting.
- A receipt whose goods became assets can be reversed and those goods can be sent
  back, while the assets were never used.
- A request names the material request it came from and takes what is short; an
  order takes its request's lines; a receipt takes what the order waits for.
- Goods that become assets are booked at delivery; receiving them is a setting,
  off. They cannot be sent back yet.
- Who asked is told: answered, ordered, arrived.

- A line may say its goods become assets in a category: one asset for each
  piece, made on delivery (or on a bill without an order) by the assets module.
- The budget column says which lines were not judged.
- An approved order is sent to its supplier as a PDF by the messages road, laid
  out by the template `procurement.purchase_order`, the way a quote is sent.
  (not tested)
- Submitting and approving a request or order, and applying a change order, ask
  the budget: open requests without an order and unbilled orders are counted
  once. The record shows the answer before. (not tested)
- An application without stock starts: `require_bound` no longer asks for
  `bind_stock`; a receipt with a stock item is still refused there (not tested).
- With stock on, request, order and change lines pick the item, a receipt the
  warehouse and a return line the serial; the name or number is kept beside the
  id. Without stock the line is typed. One serial stands on one receipt.
- Requests and orders move only by their actions (submit, authorise budget,
  approve, send back, reject, cancel, close); the status-writing service calls
  are gone. Publishing or cancelling a sourcing event takes the request context.
- The database guard lets an approved change order write its order (pc_0002).
- Stock is optional (`works_with`); lock rank 740; every id says what it is.
- Requests and orders have forms; a draft changes, and totals and units come
  from the lines and items. The supplier is a party; numbers are given.
- Change orders, approved through the application's approvals; returns to the
  supplier (part of a receipt), which draft the supplier's credit note.
- Do not buy from: a stopped supplier gets no new order, with the reason.
- `require_bound()` refuses a start with a connection missing.
- Accept and Reverse on a receipt go with its stock from page, API and bulk.
- Goods receipts with lines, accepted with their stock in one save and
  reversible; receiving above the order within a percentage setting.
- An order may stand without a requisition or evaluation.
- Requests, orders and receipts on pages and the API.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32479852085`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Tenant-only requisition, sourcing, bid, evaluation/award and purchase-order
  lifecycle extracted product-first from ERP.
- Exact Money totals, aware sourcing windows, immutable submitted offers and
  complete weighted-criteria evaluation.
- Digest-bound budget and approval facts without importing the Approvals owner.
- Deduplicated receipt observations, bounded cumulative quantities and a
  rebuildable, batch-atomic purchase-order fulfilment projection without
  Inventory writes.
- Exact requisition-to-sourcing-to-award-to-order line binding, one purchase
  commitment per requisition/award source, and bid-free sourcing cancellation
  that safely releases the requisition.
- Append-only transition evidence, caller-owned transactions and forced RLS.
