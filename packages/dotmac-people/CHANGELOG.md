# Changelog — dotmac-people

## The step waits for its last need alone (unreleased, not run)

- D-2607: pe_0003 named needs that another of its needs already implies, and an
  upgrade could break off on it. It still asks the database for all of them, and
  the same steps come before it. Corrected in place: never released.

## The mail server is asked only what the switch allows (unreleased, not tested)

- D-2614: an application with People and Integration did not start where the Mailcow
  connector is installed, and every mailbox asked for was refused: nothing said who
  decides it. "Make work mailboxes" (off at the start) now does, as a request is made
  and again as it goes out. Suspending a leaver's mailbox is never held back.
- The mail contract is asked for by the mailbox link itself: an application without
  that link asks for none.

## People stays on while a leaver waits (unreleased, not tested)

- D-2517: People could be switched off while somebody's last day was still to
  come; the day's job stopped with it and their access stayed open. It is now
  refused, with how many wait. A choice saved before the ending was ordered
  keeps People on too, with its link that closes the access (D-2520); that link
  can't be switched off alone either (D-2518).
- D-2518: a leaver whose access no link can close no longer stops the day's job
  for everybody else.

## Two desks add the same person (unreleased, not tested)

- D-2516: two HR officers who saved the same new person at the same moment made
  two persons with two staff records. A company's new staff members now queue
  until each is saved (PostgreSQL), those of an import too, so the second is told
  who is already there.

## Step pe_0025 changes its own table (unreleased, not tested)

- D-2441: it named the schema `people`, which nobody creates, and stopped every
  database there. Corrected in place: it was never released.

## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the staff, job role, mailbox, letter, recruitment, planning, work place and ending buttons. No check, right or amount changes.

## Who asked the store (unreleased, not tested)

Says whom our staff id names for a request another application sent to the
store. New link: inventory (optional).



## Record buttons take the id they are handed (unreleased, not tested)

- D-1907: these ended in an error at every press: the staff, job role, mailbox, letter, recruitment, planning, work place and ending buttons. No check, right or amount changes.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## After the money reading of the company's day (unreleased, not tested)

- Making a staff record asks the company's day once.

## The open days are the company's (unreleased, not tested)

- D-1874: who is employed, which job roles stand, which openings are still seen,
  offers and public openings are judged by the company's day (`work.today()` is
  gone). From 00:00 to 01:00 company time (ahead of world time): what ended
  yesterday is ended (narrower), what begins today has begun (wider).
- Leave as unavailability, a certificate's day and an open access line begin at
  the company's midnight (was world midnight). New records only.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: __init__, _approve,
  _cancel, _close, _ends, _give, _give_seat, _no, _not_to_cancel, _placed,
  _read, _reply_days, _required, _rows, _said, _say, _send, _suspension_days,
  _switched_on, _tell, _tell_day, _theirs, _values, _yes, ask_correction,
  call_off, change_recruiter, close_past, create_employee, destroy_past,
  entries, expire_offers, give_confirmed, head, invite, lift_suspension,
  open_one, read_rows, rehire_employee, remind, run, skills_from_training,
  suspend, tell, tell_dates, tell_lead. In a company ahead of world time,
  between midnight and one o'clock: a date of today is taken where it was
  refused as later than today (wider), and what ended yesterday counts as
  ended (narrower). Stored moments and days already stored stay as they are.

## Staff status follows the employment facts (unreleased, not tested)

- D-1459: staff are born ACTIVE; hiring, leave, suspension and ending facts
  alone move status, along the declared moves. The three running statuses
  still block taking People out. NARROWING: ST1 no new DRAFT staff; ST2
  no other writer may change status, including file and API. WIDENING: none.
- Additive pe_0035_employee_active changes only the server default; existing
  rows are retained. Its number is provisional until integration.

## A step taken inside another command (unreleased, not tested)

- A leave payout's `mark_paid` and `take_back_paid` say where they are taken
  (`inside=`); no behaviour change.

## A new mailbox's password link is sent (unreleased, not tested)

- D-1802: the step that sends it ended in an error.

## A department's head is read (unreleased, not tested)

- D-1830: whoever asked who heads a department got an error.

## Coming up on the staff list opens (unreleased, not tested)

- D-1846: the filter and its tab ask the staff whose day is near by their keys; as a fixed condition it read birth dates, which the list declares no column of, and was refused.

## Template-studio asked at its front door (unreleased, not tested)

- Functions by name instead of the module. No behaviour change.

## Names asked at the front door (unreleased, not tested)

- Files, imports, forms and document-rendering names come from the owner's
  front door. No behaviour change.

## `Employee` leaves the front door (unreleased, not tested)

- A table is no other module's to read; ask by the queries at the front door.

## `staff_seen` and `staff_ids_of` at the front door (unreleased, not tested)

- Staff records as named columns, and the records of a person.

## Publishing a shift says no more than it may (unreleased, not tested)

- D-1731: publishing asks what deciding a swap asks (left, on full-day leave or
  suspended that day). "Their employment ends before this shift." is said only
  to who has `people.last_day.read`; everybody else hears "They don't work that
  day."

## Two places that had their own answer for the last day (unreleased, not tested)

- The last working day is proposed absent also when its access was closed
  before the hourly run proposed.
- D-1736: the reporting line shows somebody through their last working day, and
  not somebody ended with no day said.

## A word for where somebody stands (unreleased, not tested)

- D-1641: `employees.standing` (not started, works here, away, has left), step
  `pe_0034_standing`. `staff_standing.follow_standing` is the one writer: at
  hiring, taking on again, ordering, moving and taking back an ending,
  suspending, lifting, leave approved or cancelled, and in the hourly job, apart
  from closing access. A word to read; nothing decides by it.
- Who reads staff reads "Standing", not the status: `status` is in no list, file,
  API or filter and the history says only that it changed. "Status" is shown to
  who has `people.suspension.read`, and is not sorted or filtered. A saved
  filter or layout that names it is refused. "Staff by department" groups by
  standing.
- D-1685: "Last day" (was "Left on") and "Comes back on" ask the new right
  `people.last_day.read` (Administrator; HR by seeing people; Payroll by name).
- D-1720: asking for a shift swap finds every colleague who has not left, so
  "not known" no longer says who has notice, is away or is suspended. Deciding
  it asks the day of the shift.
- D-1721: our own technician keeps the installer portal through the last working
  day (`employed.at_work`); suspension and "Close access now" shut it at once.
- D-1725: somebody under notice is employed until the last working day is over,
  for absence proposals, handbook, events, training, the grievance tick list,
  recruiting, job roles, invitations, work e-mail, payslip link and staff date
  greetings (one rule, `still_here`). "Close access now" still ends it at once.
- "Coming up" goes by standing: who has notice stays in it until they have left.

## Who leads whom has one answer (unreleased, not tested)

- `team_of` and `left_of` at the front door (`queries.py`), from the posts.
  D-1612: somebody suspended or gone leads nobody; the next one does. A post
  out of use no longer hides who holds it.
- D-1631: who stands in below isn't led there by those they lead themselves.
- Only your highest post in a branch says who leads you; a post you hold below
  it says nothing, except that while you only stand in there from below, the one
  whose main post it is leads you too.
- `line_above` and `leader_to_ask`. D-1599: Performance proposes the reviewer
  and the plan's leader that the person's page names. Where somebody holds the
  post above their own, the next leader up is asked; "Reports to" says so.
- `leaders_of`: everybody who leads somebody.
- D-1601: "My team" (with the team's hours and figures), the chart on a
  person's page and this week's check-ins on "To decide" show everybody a
  person leads: also of a second post, and for each holder of a post.
- Approvals is given the whole line above (`line_above` in place of
  `line_manager`). D-1632.
- Gone from the front door: `resolve_manager`, `resolve_direct_reports`,
  `resolve_approval_chain`, `manager_of_employee`, `manager_of_person`.
- D-1638: a request (leave, attendance correction, an approval's manager step)
  that passes an empty post set to notify HR tells whoever holds
  `people.employee.change`, once for each post and day.

## The learning link moved to learning (unreleased, not tested)

- `people_learning` is in dotmac-learning now; this module no longer needs it.
  New at the front door: `COURSES`, `CoursesDone`, `open_departments`, `employed_in`,
  `department_of` (`queries.py`).

## The duties link moved to compliance reporting (unreleased, not tested)

- `people_duties` is in dotmac-compliance-reporting now; this module no longer needs it.

## The visits link moved to work orders (unreleased, not tested)

- `people_work_orders` is in dotmac-work-orders now; this module no longer needs it.
  `NOT_BACK` is at the front door.

## The tickets link moved to ticketing (unreleased, not tested)

- `people_ticketing` is in dotmac-ticketing now; this module no longer needs it.
  `AWAY_WORK` and `AwayWork` are at the front door.

## The assets link moved to assets (unreleased, not tested)

- `people_assets` is in dotmac-assets now; this module no longer needs dotmac-assets.

## Data that holds no money says so (unreleased, not tested)

- D-1717.

## The leads link moved to sales (unreleased, not tested)

- `people_sales` is in dotmac-sales now; this module no longer needs dotmac-sales.

## People answers payroll at its front door (unreleased, not tested)

- `payroll_facts` and `payslip_address`: the leave, days, numbers and payslip
  address stay People's and are written by People. Figures and words unchanged.

## Joining and leaving lists moved to dotmac-projects (unreleased, not tested)

- Import `checklists` and `staff_steps` from `dotmac_projects`. People no longer
  needs Projects; the extra `lists` is now on dotmac-projects.

## Payroll's three files moved to dotmac-payroll (unreleased, not tested)

- Import `payroll_days`, `payslip_mail` and `payroll_final_papers` from
  `dotmac_payroll`. Codes and behaviour are unchanged.

## Staff named for a claim from another application (unreleased, not tested)

- `expenses.staff`: whom our own staff id names, for a claim another
  application sends.

## Merging somebody on the staff (unreleased, not tested)

- D-1528: it asks `people.employee.change`.

## Party is used by its front door (unreleased, not tested)

- What this module takes from Party (the openers' rights) comes from `dotmac_party` itself.

## A mailbox for somebody who joins (unreleased, not tested)

- Composed beside the integrator and Party (link `people_mailbox`), switch "Make
  work mailboxes" off at the start: a record of the mailbox is saved before the
  mail server is asked, the person sets the first password once by a link to
  their private address, and the box is suspended after their sign-in here has
  closed. An existing mailbox is never taken over. Step `pe_0033_work_mailbox`.
- New event `people.employee.left.v1` (staff id and last day), told where access
  ends.
- A leaver's box that is not closed, and an address that has to be chosen
  again, are told to whoever can act. No new right.
- Not proven on any mail server: see `dotmac-connector-mailcow` README.

## A swap asked from My shifts (unreleased, not tested)

- A published shift offers "Ask to swap" on My shifts: the colleague is named
  by e-mail and the swap waits for who decides swaps. No new right.

## Papers on the staff record (unreleased, not tested)

- The staff record takes files. Their names and content ask
  `people.private.read`, as a contract's files do.

## Pay and bank details out of the history (unreleased, not tested)

- **Narrows:** the history keeps only THAT the hour rate of a job or grade changed, by whom and when.
  Older lines are hidden the same way when read; no migration (D-1482).

## Rights a page looks up (unreleased, not tested)

- P1: People loads without Party again: the openers' rights reach the staff page through the birth-date road.
- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).

## Colleagues can be chosen (unreleased, not tested)

- D-1396: somebody who works here is offered by name to whoever reads Party's list (installer, project member, holder, driver). A draft or a leaver is not.

## Private records on other roads (unreleased, not tested)

- "My details" keeps every handbook text a person confirmed, with the edition in
  force now beside it (not tested).
- A joining or leaving list whose template can't be used says so in words, not
  in the log's text (not tested).

- Closing an employment ends its open suspensions on the last day (D-1257).
- With no day between and access still open, taking somebody on again also
  asks `people.employee.end` (D-1256).
- Nobody takes themselves on again (D-1255).
The message opening a discipline case names its record and hides its recipient.

## 0.1.0a3 — unreleased

- Leave is refused one request at a time, each with its own reason (D-1202, not tested).
- "Reports to" on the staff list and a reporting line on a person's page; a
  qualification and a contract take files; a discipline case takes evidence
  until decided; leave requests are approved or refused over ticked rows, each
  its own decision; the joining list can give named steps to the new person
  (setting, empty). Not tested.
- A contract's files, and their names, ask the right to private staff details
  as well (`file_rights`). Not tested.
- The hand-over page and the end-employment form show how many claims, advances,
  cards and bookings of a leaver are still open (not tested).
- The staff list another application reads says the department's name
  (`pe_0028`, not tested).
- A payslip mail that waits to be sent when its person is suspended or held stays back and goes after a lift (within 12 days) (D-1124, not tested).

- A case's details say that the person reads them (not tested).

- An unanswered case or invitation waits on "My records" with its last day (not
  tested).

- "My cases", "My shifts" and "My invitations" reach the person: the three kinds
  declared it where nothing read it (not tested).

- What a leaver holds stands on the hand-over list; a setting, off, makes ending wait for it.

- Staff pages from the definitions; contracts, leave, attendance and private
  details (`pe_0002`); the end of an employment closes access (not tested).
- Names, grades, dependants, qualifications, required courses, late and early
  requests, joining and leaving lists, check-in position, approved leave sent to
  workforce (not tested).

## Unreleased

- HR records a staff member's date of birth (private staff rights); it is the person's one date of birth. (not tested)
- The staff list another application reads adds nobody who left long ago and
  drops a leaver's name and e-mail after the set days (30) (not tested).
- The rights a key reads the staff list with are not sensitive, so a key can carry
  them; no role holds them (not tested).
- A published list of staff (name, work e-mail, standing, joining and last day) for another application; no key holds it by default. (not tested)
- A discipline decision can be withdrawn with a reason; the case keeps it and says so (pe_0021; not tested).
- The person is told when a decision on them is withdrawn, without details (D-852; not tested).
- A discipline decision can be withdrawn with a reason; the case keeps it and says so (pe_0026; not tested).
- A job title has a return group (choices: a setting). `people.headcount_at_end`:
  staff numbers by group, nationality and gender, "not recorded" where unknown
  (pe_0029, not tested).
- Suspension with or without pay; the location may be asked only by "My work"
  while the setting is on; private details are kept out of the history; courses
  reach the page through `people_learning` (not tested).

- Public lookups by organisation: `employee_for_person`, `person_for_employee`
  and `manager_of_employee` (`EmployeePerson.active` marks the inactive), and
  `manager_of_person`, the standard answer to who a person's manager is.

## 0.1.0a2 — 2026-08-28

### Added

- Adds the first cutover-sized public surface: immutable Employment Type
  records, tenant-scoped search and exact-code query/page reads, typed
  create/revise/lifecycle commands, active-reference validation, and
  source-ID-preserving reconcile.
- Namespaces the complete normalized Employment Type decision-state
  fingerprint (code, name, description and active state) as `et1`, with
  length-prefixed typed fields, tenant and record identity, and an explicit
  absence encoding. Creation/update provenance is preserved and compared
  separately rather than folded into the semantic decision digest.
- Carries the owning tenant UUID on every immutable record so an assembly
  projector can refuse a record from another scope before writing a local
  compatibility table.
- Preserves timezone-aware source creation and update instants during
  reconciliation; a legacy null update instant deterministically adopts the
  source creation instant because the owned table requires both timestamps.

### Compatibility

- Keeps a1's `create_employment_type(CreateCatalogEntry)` ORM-returning entry
  point as a compatibility adapter over the same internal create decision.
- Adds no table or migration: a2 changes the typed public contract over the
  existing `mod_people.employment_types` owner.
- Uses the kernel's public engine-free transaction surface and therefore
  requires `dotmac-kernel>=0.1.0a98`; consuming applications retain ownership
  of engines, sessions, and the outer transaction.

## 0.1.0a1 — 2026-08-18

### Added

- Extracts ERP's employment lifecycle, organization catalogues, position tree,
  temporal assignments, and date-aware vacancy-routing behavior behind a
  kernel Party identity reference.
- Creates six directly tenant-scoped tables with composite identity, composite
  internal foreign keys, forced row-level security, and tenant-role grants in
  the root module migration.
- Enforces primary assignment interval exclusion in PostgreSQL rather than
  inheriting ERP's open-ended-only partial indexes.

### Deliberate exclusions

- No duplicate person/contact record, manager cache, department-head employee
  pointer, persisted vacancy cache, payroll/compensation field, delivery side
  effect, credential, or product-specific integration.
