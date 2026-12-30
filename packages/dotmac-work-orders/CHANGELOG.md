# Changelog — dotmac-work-orders

## A visit read by its number (unreleased, not tested)

- `service.visit_numbered`, for the visit asked from an outage (D-2008).

## Who is on a visit, for who asks (unreleased, not tested)

Says which visits a person is on, so that their requests to a store are theirs
to see (`inventory.own_jobs`).

## The open days are the company's (unreleased, not tested)

- D-1874: visits on the calendar are of the company's days: a visit in the first
  hour of a day is on that day (was the day before).

## A private list is no project of a work order there (unreleased, not tested)

- The matched project is asked of projects. A leaving list is not found: the row names no
  project, and one that named it loses its number and name when next matched (D-1783).

## A job's step says where it is taken (unreleased, not tested)

- The kept presses job names each of its three steps as a whole word, so that
  the lifecycle register reads it (D-1789). No right given, no road opened.

## Customer accounts are asked of customers (unreleased, not tested)

- Same rows as before; no table of customers is read here any more.

## What installers earn asks a right (unreleased, not tested)

D-1654: "Installer earns", its currency, "Company paid" and "Our own employee" ask
`work_orders.earning.read`, which "Approve amount" opens. It opens no visit: it adds
the columns for somebody who reads visits already. An installer reads their own
amount as "You earn". Contractors' portal pages showed none of the four and still
show none.

## A leaver's visits, said by work orders (unreleased, not tested)

- The `people_work_orders` link is work orders' own now: same code, right and sentences. In
  "To hand over" the sort "Visit" may stand at another place.
## Places said on visits (unreleased, not tested)

- The `customers_visit_places` link comes from dotmac-customers: same code,
  switch, settings page and rights. Among "what hangs on an address" the open
  visits may stand at another place.

## A visit's questionnaire is chosen, never typed (unreleased, not tested)

The visit's box lists the declared questionnaires; a form, the API and a file
refuse any other with a sentence, and so does a kind of visit's "starts with"
setting. Narrowing Q4: a code no questionnaire has can't be set any more. One
already stored stays until somebody chooses another.

## A visit's questionnaire is answered once, by who may change the visit (unreleased, not tested)

D-1791, D-1792: the button and its page ask the visit's owner. Narrowing: Q1
Forms' right alone no longer answers about a visit the person can't change; Q2
no answer about a finished or cancelled visit; Q3 no second answer about the
same visit. A questionnaire code no questionnaire has (a slash too) is "not
found". `bind_questionnaires` is gone: Forms' road says what is answered.

## The questionnaire is answered from the visit (unreleased, not tested)

D-1780: a button "Answer the questionnaire" on a visit that is scheduled, dispatched, in progress or paused and still unanswered, for who may fill in questionnaires; it opens Forms' page about that visit. Without Forms there is no button. Widening, in the standard roles: the Field technician gets `forms.questionnaires.fill`, which answers any declared questionnaire under their name.

## The sale link moved to sales (unreleased, not tested)

- `work_orders_sale_customer` is in dotmac-sales now; this module no longer needs dotmac-sales.

## Work orders between applications (unreleased, not tested)

J77, D-1424. A list `work_orders` for another application (number, sort, status,
planned and done day, project; never a title), kept by a job, read with a key.
An application that composes `with_their_work` keeps the other application's work
orders read only, with its own project where the integrator has matched theirs.
Migration `wo_0012_between_apps`.

## A contractor can be planned a visit (unreleased, not tested)

D-1617: "Plan" and "Move" also offer contractors, after our own people, while "Contractors see their visits" is on: whoever the new point `work_orders.outside_installers` names for the visit's day. The planning rules and the times offered to a customer stay with our own people. "Check before it goes" says when a planned contractor has no running contract that day, is not to be used, has no contractor sign-in, or contractors don't see visits now.

D-1640: `outside_on_visits` names whoever is on a visit and not of the crew, so the planning page no longer says "Unknown" for a contractor.

## Approving a visit that used material (unreleased, not tested)

D-1344: whoever approves visits approves those with material; the stock follows on the ground `work_orders.visit_approved`. New setting "Somebody else approves a visit's material", off.

## Jobs of the other application (unreleased, not tested)

- Another application may find a visit by number or title (`work_orders.visit.find_share`, off; D-1361).

## The two-customers refusal names nobody (unreleased, not tested)

- D-1461: a visit whose service is another customer's is refused without either name.

## A refusal of a visit is said (unreleased, not tested)

Planning, handing over, material, signature and time refusals were answered
"Internal error". Each now says its sentence to staff.

## Unreleased

- The number of tries at a kept press is on the settings page, 30 at most (D-1198, not tested).
- A kept press is not finished for somebody whose access is on hold; "Leave it approved" pressed while the job runs stands; one unforeseen failure no longer stops the other presses (D-1173, D-1174, D-1190; not tested).
- A press made while the finance application had the visit is finished by the job "kept_presses" once it is released, through three job-only actions, only with the right of who pressed; tries are a setting (not tested).
- A visit asked back from the finance application answers "asked", so nothing
  that follows a done press runs; "Leave it approved" is offered while a visit
  is asked back or waits to be pressed again (D-1095, D-1097; not tested).
- A visit another application pays: "Take back the amount" and both "send back"
  presses ask it back and change nothing; "Leave it approved" ends the asking.

- After a visit, identity paper requests close or are filed by their declared
  steps; an unsent photo is taken off first (D-1062; not tested).
- A merge leaves a finished visit's assignee as it was. (not tested)
- "Choose by rules" goes on to the next person who fits and refuses only when
  nobody is left, saying why for each (not tested).

- A visit shows what the planning rules chose and why (not tested).

- "Not good, send back" and "Take back the amount" ask the bill first; sending
  back an approved amount needs the right to approve amounts (not tested).
- So does "Take the approval back" while an amount is approved (not tested).
- "Not good, send back" and "Take back the amount" ask the bill first; sending
  back an approved amount needs the right to approve amounts (not tested).
- So does "Take the approval back" while an amount is approved (not tested).
- After a visit, identity paper requests close or are filed by their declared
  steps; an unsent photo is taken off first (D-1062; not tested).
- A merge leaves a finished visit's assignee as it was. (not tested)
- A visit of a service another customer takes over is called off; a begun one
  refuses the take-over.

## 0.1.0a2

- A customer asked again to choose a visit time is told again (D-775).

- When a payment goes back, the roles of "Who is told when a sold visit waits
  for payment again" hear of it; the visit stays. Paid again, the sale's own
  visit asks its customer for a time where customers choose, also when nobody had
  asked before (not tested).
- The notice "Visit planned or moved" now says every plan too, with or without a
  technician, and again when a visit is moved back. Whoever did not switch it off
  sends it for every plan; a change request's own "Your visit is planned" is gone
  (not tested).
- On a phone: material taken back before approval, the address opens the
  phone's map, the day is on the visit page, and a photo can be shown to the
  customer (by installers only where switched on). Not tested.
- A visit with material from its installer's own stock can't go back to the
  planner: approve it and make a new one (D-776).

- Who may approve a visit may say the work isn't good, with a reason: back to the
  same installer, or to the planner. The visit is open again, the installer's
  amount is no longer approved, and the customer hears nothing until a new time
  is planned. "Right the first time" counts a send-back (not tested).
- Tells PON access the serial numbers of a done visit, and which visit used one
  (not tested).
- A visit can name a ticket ("Make a visit" on the ticket page) and keeps the
  sold line of its project; visits of a cancelled line still in draft are let go,
  and a planned one stops the cancelling (not tested).
- A visit is a defined record: planned, started, done, or not done with a reason;
  `wo_0002` adds the planned day, installer, contact, questionnaire, material,
  service and earning fields, and `visit_materials`.
- An installer sees only their own visits in the portal, never amounts.
- A visit names its project and task, the skills it asks and how long it is
  expected to take; accept, on the way and arrived are steps; time worked leaves
  pauses out (`wo_0003`).
- "Choose by rules" asks the workforce rules where nobody is chosen; a person's
  choice is never replaced.
- The material a visit books counts in its project's cost.
- A cancelled sales order marks what it started; nothing is cancelled by itself.
- A visit drafted from a sold line is given its service as soon as one exists
  (`bind_service_of_line`), so finishing it starts the service.
- A sold item listed in "Sold items that need a visit" drafts one, once per
  order line, and tells the order how far it is.
- A project step that asks for a visit gets a draft one; a finished and an
  approved visit say so (ids only); approved installer amounts count in the
  project's cost. Not tested.
- "Approve visit" (staff with the material right) takes the recorded material out
  of stock in the same save; the visit is then fixed.
- A finished installation with a service raises
  `work_orders.installation.ready.v1`; nothing is switched on.
- Gaps: in the portal an installer cannot yet record the material used, add
  photos or fill the questionnaire; these wait for the words that declare them
  (COMPOSED-ACTIONS). Photos asked as completion evidence are not yet taken from
  the record's files.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32480875763`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Product-first physical-work execution lifecycle based on Sub's authoritative
  internal-crew WorkOrder behavior and focused transition tests.
- Independent `wo` lineage in `mod_workorders`, with tenant-composite identity
  and forced RLS.
- Opaque product subjects and assignees, assignment history, work logs, notes
  and evidence without workforce, dispatch, inventory or product consequences.
