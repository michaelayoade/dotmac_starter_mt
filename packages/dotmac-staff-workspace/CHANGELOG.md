# Changelog — dotmac-staff-workspace

## Registration has a limit on attempts too (unreleased, not tested)

- `rate_limit_startup_check` asks a limit for `POST /auth/register` as for the
  two sign-in routes: list it in `ANONYMOUS_RATE_LIMIT_ROUTES`. An application in
  production that doesn't is refused at the start.
- `POST /auth/register` says that registration is closed before it says what is
  wrong with the form.
- `POST /auth/login` takes an address as the sign-in page does, and `/auth/me`
  gives the account's own back. Before, somebody whose address the form's check
  refuses, such as one under `.local`, signed in on the page and got 422 here.

## The server commands say which application they are (unreleased, not tested)

- D-2540: `first_administrator` and `server_commands` saved nothing, because the
  history refused a line without an application. They now say it as the web start
  does: `SOURCE_APPLICATION`, else the name of `--assembly`. `server_commands`
  with neither is refused before anything is done; the command that
  `first_administrator` prints carries `--assembly`.
- They also work with the application's own setting defaults and database, where
  it declares them. `first_administrator` refuses an application without the
  staff sign-in.
- D-2545: `reset-second-step` also tells an address taken off lately. Without the
  app key the reset goes on and says that it was not told.
- D-2562, D-2563: nothing that is wrong with the keys stops that reset. It says
  why, and `old addresses told: yes/no`, in the history too.
- D-2564: `first_administrator` refuses a composition and a database that don't
  belong together; the other server commands warn and go on. Both print the
  application's name.
- D-2565: a composition that doesn't hold together is refused in words.

## New user refuses somebody who is here already (unreleased, not tested)

- D-2541: "New user" with the e-mail of a person HR had added made a second
  person, whose account stayed open after the staff record ended. It now also
  asks the address book, where one is installed, and says to invite them from
  their record. An address without a full domain ("ada@intranet") is refused
  at its box, on the API too.

## Customer service does not open Ways to pay (unreleased, not tested)

- D-2335: `agent` and `supervisor` no longer get `billing.invoice_setup.read`
  with seeing billing.

## Who may type the bank details on invoices (unreleased, not tested)

- The standard pack gives `billing.invoice_bank_details.change` where billing is
  set up (head of finance). Wider by that one right.

## A list page draws the list's own create action (unreleased, not tested)

- Every `on="list"` action is a button on the list's page for who may use it.

## The staff application by itself (unreleased, not tested)

- `STAFF_SESSION` and `staff_facet()`: the sign-in and admin area an application
  composes, so none copies them from another.
- The setting "Who may register" is on the sign-in settings page
  (`staff_auth.sessions`). An application that placed `auth/registration_policy`
  itself must take its own placing out, or it is refused at start.

## The network roles ask for a visit from an outage (unreleased, not tested)

- D-1972: the standard pack gives `network_operator` and `network_manager`
  `network_assurance.incident.ask_visit`. Wider: they can make a draft visit.

## An invitation after a password sign-in is told (unreleased, not tested)

- D-1929: it was called a first password where no link had been used before.

## The Administrator opens the whole regulator's file (unreleased, not tested)

- D-1042: the standard pack gives the `admin` role `customers.leaving.read` and
  `compliance_reporting.other_figure.read`. Wider: that role reads why customers
  leave and other applications' figures. Reading only.

## People without an address count their own tries (unreleased, not tested)

- On the account pages, people without an e-mail address shared one count of tries; each is now counted by their own id.

## A password changed on My devices is told (unreleased, not tested)

- D-913: the change on one's own account page tells the person, as a change through a link does.

## A changed password and a server reset are told (unreleased, not tested)

- D-913: `server_commands ... --assembly app.assembly:assembly` lets `reset-second-step` tell the addresses confirmed under My devices; without it the command says they were not told.
- A password changed through a link is told to the person; a first password is not.

## Close all held goes on past a passed-over record (unreleased, not tested)

- D-1905: declares `access_admin.staff_offer.passed_over`; one passed-over record ended the whole press in an error.

## Give Staff asks your own code (unreleased, not tested)

- D-787: Give Staff on "Sign-ins without Staff" is one person at a time, with your own code. NARROWING: no more many rows at once; without a second step set up it can't be pressed.

## A moved sign-in address is in the history (unreleased, not tested)

- D-789: declares `access_admin.user.address_changed`.

## Old keys, retired roles and who holds what (unreleased, not tested)

- WIDENING: a right password clears the account's tries from that address; a
  role retired before a module declared it can be used again (it is still never
  retired); "Who holds which right" also shows API keys, jobs, suspensions and
  leave to whoever gives roles.
- NARROWING: on renewing a key the old one can end at once; withdrawing one can
  take the one it replaced with it.
- D-1913: the page says that holders of a retired role keep its rights.

## Standard roles: following a store's answer is nobody's (unreleased, not tested)

`inventory.store_request.follow` is listed as left to nobody: only the job holds
it. No role changes.

## The Administrator opens the whole regulator's file (unreleased, not tested)

- D-1042: the standard pack gives the `admin` role `customers.leaving.read` and
  `compliance_reporting.other_figure.read`. Wider: that role reads why customers
  leave and other applications' figures. Reading only.


## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _series, _shown. In a
  company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## An error on a new line is shown (unreleased, not tested)

- D-1802: the form ended in an error instead of showing what was wrong.

## A form with tick boxes remembers what its boxes opened with (unreleased, not tested)

- D-1758.

## A box for records you may not read is not drawn (unreleased, not tested)

- **Narrows** (D-1744): an optional record box of a kind the person may not read is gone from the form; what the record holds there stays.

## Standard roles: presses nobody of daily work had (unreleased, not tested)

Widening, by name:
- Network manager (D-1773, D-1770): `ipam.routed_block.change`, `network_control.device_firmware.change`, `network_control.device_preset.change`, `network_control.olt_profile.change`, `network_topology.network_path.change`, `usage.usage_accepted_month.read`.
- Commercial manager (D-1774): `content.content_plan.change`, `referrals.code.change`, `referrals.programme.change`.
- Head of finance (D-1775): `payables.supplier_refund.reverse`, `procurement.supplier_return.approve`, `tax.customer_treatment.change`, `tax.position.change`.
- HR manager (D-1776): `learning.track.change`.
- Supervisor (D-1777): `communications.suppression.read` and `.change`.
- Staff (D-1778): `template_studio.notices.preferences`.
- Administrator: `compliance_reporting.settings.read`, `reporting.settings.read`.
- Field technician (D-1780): `forms.questionnaires.fill`.

## Planner and field technician ask for material (unreleased, not tested)

D-1761, the standard pack (a widening): they make, change and submit material
requests and their lines. Approving, issuing, cancelling and asking to buy stay
with Stores.

## Standard roles: letting a contractor in (unreleased, not tested)

Purchasing also gets `procurement.vendor_person.sign_in`, `party.company_contact.change`,
`party.contact_point.change` and `projects.project.read`. Releasing material a vendor asked for moves from the
Administrator to Stores and assets.

## A shut portal mails no link on a changed address (unreleased, not tested)

## A shut portal is said before anybody is invited (unreleased, not tested)

## The administrator holds `portal.manage` (unreleased, not tested)

## Switching charging on is given by name (unreleased, not tested)

- `money_flows.charging.switch` is out of the Head of finance's rights, in
  `nobody` and in that role's `without`; `money_flows.charging.stop` is added.

## Customer service no longer reads the company's day book and checks (unreleased, not tested)

- D-1678: `billing.report.read` is in `without` of Customer service and Customer
  service lead. They keep every customer's invoices, payments and what is owed.
  Applying the pack only adds: where one of them holds the right already, an
  administrator takes it off.

## Purchasing no longer reads what own employees earned per visit (unreleased, not tested)

- D-1635: `payables.supplier_visit.read` is out of the levels and given by name
  to Auditor, Payables clerk, Accountant and Head of finance. Purchasing keeps
  bills and contractors' invoices. Applying the pack only adds: where Purchasing
  holds the right already, an administrator takes it off.

## `staff_access` at the front door (unreleased, not tested)

Purchasing also gets `procurement.vendor_person.sign_in`, `party.company_contact.change`,
`party.contact_point.change` and `projects.project.read`. Releasing material a vendor asked for moves from the
Administrator to Stores and assets.

## A shut portal mails no link on a changed address (unreleased, not tested)

## A shut portal is said before anybody is invited (unreleased, not tested)

## The administrator holds `portal.manage` (unreleased, not tested)

## Switching charging on is given by name (unreleased, not tested)

- `money_flows.charging.switch` is out of the Head of finance's rights, in
  `nobody` and in that role's `without`; `money_flows.charging.stop` is added.

## `staff_access` at the front door (unreleased, not tested)

- Six narrow calls (close, suspend, invite, give, held, keys) for the module
  that ends and opens staff access. No new right.

## A lost file says so (unreleased, not tested)

- The files of a record name one the storage lost.
- The Administrator role gets `files.files.look_after`.

## Data that holds no money says so (unreleased, not tested)

- D-1717.

## Switching charging on is given by name (unreleased, not tested)

- `money_flows.charging.switch` is out of the Head of finance's rights, in
  `nobody` and in that role's `without`; `money_flows.charging.stop` is added.
## `staff_access` at the front door (unreleased, not tested)

- Six narrow calls (close, suspend, invite, give, held, keys) for the module
  that ends and opens staff access. No new right.



## Staff differences (unreleased, not tested)

One read-only list for administrators of where the staff another application keeps and the users here disagree: employed there and linked to nobody, left or suspended there and still signing in, employed there with sign-in off, a linked record gone, a different e-mail. "Signs in here, unknown there" shows only when every staff list in use is known to be whole.

## The first administrator's second step (unreleased, not tested)

- D-1571: the server command no longer prints an enrolment code that stops working when the password is chosen; it prints the command that makes one afterwards.

## Stock accounts and the staff list (unreleased, not tested)

- **Widens, by name:** the Head of finance chooses the accounts stock is booked to and
  approves counts (D-1498); the Administrator reads the staff another application sends
  (name, e-mail, department, standing; D-1501).

## The Administrator opens tickets (unreleased, not tested)

- **Widens, by name:** the Administrator opens every ticket and what a customer wrote in
  it, and sees a contact's tickets in the inbox; not the internal notes, no work on a
  ticket, no list as a file. A duty's complaint file needs it (D-1483).

## Who changed a record (unreleased, not tested)

- **Widens, by name:** Customer service, Customer service lead, Team lead, HR manager,
  Head of finance, Commercial manager, Network operator and Network manager read a
  record's history on its own page (`audit_history.read_record`), not the History page
  (D-1468).

## The Customer service lead merges customers (unreleased, not tested)

- D-1528: `party.merge`, a widening. A staff record still asks People's right.

## Rights a page looks up (unreleased, not tested)

- D-1453: `permission_codes` is the kernel's `page_codes`.
- D-1455: "My team" in What waits for me looks up the right it asks.

- D-1466: the Head of finance takes journals, invoices and payments out as files.

## Every role does its own daily work (unreleased, not tested)

D-1399, D-1400, D-1360, D-1362, D-1376: rights by name so that a role holding a press can also open its page and fill its boxes; presses moved off the Administrator, who could complete none of them (applying only adds, so a company that applied the pack keeps them); `publishing.release.change` and `operational_escalations.escalation.change` are no longer nobody's; `billing.account.correct_holder` is given by name only.

## A connection key names its application (unreleased, not tested)

- The keys page chooses the application a key for a connection is for, from this application's own connections (`staff_workspace.other_applications`); a right of a list that tells callers apart needs one. Renewal copies it and is refused where the connection has ended.
- Such a key carries only rights the composed lists (and the job search) declare, no longer any right ending `.read`, `.contacts` or `.find_share`. The page shows "Names no application" and "No connection".
- A person's key with a right of such a list is refused when it is made, and a key with one that names no application is not renewed.

## Work orders and purchasing between applications (unreleased, not tested)

The standard pack: the two lists another application's key may read
(administrator); "Work orders there" (planner, accountant, head of finance,
auditor) and "Purchasing there" (planner, purchasing, auditor).

## `staff_access` at the front door (unreleased, not tested)

- Six narrow calls (close, suspend, invite, give, held, keys) for the module
  that ends and opens staff access. No new right.

## Visits are reviewed and their points kept (unreleased, not tested)

D-1349: `visit_review.change` at approve and `review_point.change` at set up of Work orders; both reach the Planner.

## The Payables clerk makes the bill of an order or a delivery (unreleased, not tested)

D-1345: two rights added by name.

## Jobs of the other application (unreleased, not tested)

- A form box whose words may not stand in an address is asked by POST, on Enter or Find; a confirmed job of the other application links to it there (D-1361).

## Jobs of the other application (unreleased, not tested)

- A key for a connection may also carry rights ending `.find_share` (D-1361).

## Unreleased: claims paid by another application

- Rights pack: the rights of staff claims paid by another application, both
  sides. Not tested.

## Unreleased

- Standard rights pack: thirteen rights get their place and "Do not charge" moves to the Administrator (D-1321, D-1322; not tested). The Network manager changes WireGuard peers and sign-in profiles; who only sees projects no longer reads the list a project is offered by.

- Rights pack: the HR manager sees that health is a cause of an improvement plan
  (`performance.health.read`), by name. Not tested.
- Staff feed: the department the other application says is kept and shown
  (`sw_0002`, not tested); no right comes of it.
- Staff feed (not tested): everybody suspended over there counts, and Super
  administrators already closed; a newer version is always taken and an answer
  goes along with a corrected start day; only somebody with a hold keeps the
  stop on; "Close all held" passes over whom it can't close and names them.
- The staff list says since when each one waits; the days between reminders are
  a setting, 1 (not tested).
- A key can be made for a connection between apps: it only reads, outlives its maker, and needs access_admin.connection_keys.manage. (not tested)
- Closing a person's access can be recorded as done by the system, with source,
  connection and version, never as a person (not tested; nothing calls it yet).
- A record's files can be shown to the customer (or another audience the kind
  is shown to with files), and hidden again (not tested).
- Standard role pack: signing a closed month's reports goes with the role that closes the month, no longer with the administrator (not tested).
- Standard role pack: signing a closed month's reports goes with the role that closes the month, no longer with the administrator (not tested).
- A record's files can be shown to the customer (or another audience the kind
  is shown to with files), and hidden again (not tested).
- Before closing is switched on (not tested): a day still to come counts as
  still here; taking a closing back asks the own code, and roles the right to
  give them; a vanished record gives nothing back; a corrected last day is the
  same leaving; the stop lasts until somebody has looked and names Super
  administrators; only connections in use count; users of the outside provider
  can be linked; saving the switch leaves it off and switching on says who is due.
- Staff another application tells of: offers, linking by a person, closing on the last day (off until a Super administrator switches it on), a stop that holds, and taking a wrong closing back. First tables of this module. (not tested)
- Linking a staff record shows what closing would end before the press. A
  suspension over there holds a Super administrator too, never the last one;
  their closings don't count towards the stop. Users without a link are listed
  while closing is still off (not tested).
- A record's files can be shown to the customer (or another audience the kind
  is shown to with files), and hidden again (not tested).
- A key can be made for a connection between apps: it only reads, outlives its maker, and needs access_admin.connection_keys.manage. (not tested)
- Closing a person's access can be recorded as done by the system, with source,
  connection and version, never as a person (not tested; nothing calls it yet).
- Standard role pack: signing a closed month's reports goes with the role that closes the month, no longer with the administrator (not tested).
- Standard role pack: signing a closed month's reports goes with the role that closes the month, no longer with the administrator (not tested).
- Staff link their own account at another provider and confirm with their code; a super administrator puts a connection off; leaving puts links off; the setting 'Everybody at the outside sign-in provider is staff' is gone.
- The standard pack gives the HR manager `learning.activity.change` by name.
- Rights pack: staff numbers for returns to the Accountant and the Administrator,
  by name (not tested).
- A key can be made for a connection between apps: it only reads, outlives its maker, and needs access_admin.connection_keys.manage. (not tested)
- Closing a person's access can be recorded as done by the system, with source,
  connection and version, never as a person (not tested; nothing calls it yet).
- A record's files can be shown to the customer (or another audience the kind
  is shown to with files), and hidden again (not tested).
- Standard role pack: signing a closed month's reports goes with the role that closes the month, no longer with the administrator (not tested).
- Standard role pack: signing a closed month's reports goes with the role that closes the month, no longer with the administrator (not tested).
- Standard role pack: signing a closed month's reports goes with the role that closes the month, no longer with the administrator (not tested).
- A record's files can be shown to the customer (or another audience the kind
  is shown to with files), and hidden again (not tested).
- The kept name of an optional record is a link to its page, on lists, record
  pages, lines and related rows, where that module is on and the person may
  see the record (not tested).
- An action that is switched off (`when=`) is not drawn.

## 0.1.0a1 — unreleased

- The map takes its background from the connected tile supplier; the page's content policy allows that one host only (not tested).
- Draws the map page type: layers by right, each item opens its record, works without a background (not tested).
- `signin.first_administrator`: once, on the server, the organisation and its
  administrator, who chooses a password by one-time link (not tested).
- Invitation, password link, change and forgotten password by the messages road;
  my devices; enrolment codes and second-step reset from the access pages; API
  keys; portal access; session limits per role.
- The full administrator may give any right (recorded); a code role gets its row
  when first given; leaving ends devices, links, keys and portal sessions.
- Outside (OIDC) sign-in on the sign-in page, followed by the second step.
- Sign-in: second step (authenticator, recovery codes, enrolment code,
  remembered device) on the sign-in routes; idle time, renewal and the person's
  own sessions; password by one-time link; `signin.server_commands`.
- Creating users, the leaver revoke, role management and grants are marked
  sensitive: the role that reaches them needs the second step by default.

- A form with offered fields: what is posted and was not offered refuses the save,
  typed values stay, a colleague's change is shown.
Shell, landing, Quick View (`/peek/{kind}/{record_id}`), search (`/search`),
menu assembly and error pages. Source only; not published.

Lists declared from data take CSV or Excel files (all that matches, or the
chosen rows) and draw tabs with counts read in one statement. `record_page_handler`
is exported; record links keep an attached app's prefix; a record with nothing
beside its title previews; no export button for somebody the export would turn
away; `install_app_page` refuses to start before `install_workspace`.

`install_app_page` / `AppPage`: the staff page inside an app that still has pages
of its own, holding that app's menu links. `module_entries` gives the attached
pages a person may open, for the app's own menu. An error page waits
`error_menu_seconds` (1.0) for that menu and is then drawn without it.

Staff sign-in (`signin`) and access administration (`access`) moved in from
the unreleased `dotmac-staff-auth` and `dotmac-access-admin`; routes,
permissions, settings, audit actions, templates and cookies are unchanged.
Needs kernel word sets (`ModuleManifest.word_sets`).

The list and record pages can be composed alone (`pages_module`) by an app with
its own people and sign-in; `module` is unchanged.
- `people_leaver`, composed beside `people`: the end of an employment closes
  staff access by the leaver road (not tested).
