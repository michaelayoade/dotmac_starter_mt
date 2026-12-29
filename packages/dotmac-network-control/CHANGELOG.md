# Changelog

## A move of logins stands on the right table (unreleased, not run)

- D-2579: nc_0018 named the table `device_accesses`; it is `device_access`.
  Corrected in place: never released.

## The observation says a flagged clock (unreleased, not tested)

- `clock_off` on the access observation.

## A session report says its row's times (unreleased, not tested)

- Three optional fields on the observation contract.

## Unreleased (28 December 2026)

- Removed: the network command record definition and its two rights are gone (left
  over). The command calls stay, as the network suite publishes them. The table, its rows and its upgrade steps stay.

## Calls the type check could not follow, and presses (unreleased, not tested)

- D-1898: "The old server is gone" keeps the reason it asks for, with who said it (audit line). The action is declared and worded. Narrowing and widening: none.

## What the sending forms show reads its row by id (unreleased, not tested)

- "New logins go here", "Server replaced" and "Move every login here" take
  the row's id as an id when they draw their lines, as the other forms do.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _checked_today, retire.
  In a company ahead of world time, between midnight and one o'clock: a date
  of today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## Shared keys that wait after a restore are counted (unreleased, not tested)

- App health counts them with the other network orders.

## Unreleased

- The carrier of remote access says it sends through the integrator. Not tested.

- Every place that names a connection is chosen from those that are set up and
  can do what it needs: a row of "what may be sent", a new device connection,
  a preset's device server and the server whose new devices are listed. A
  stored name that is none of them says "Not found: choose a connection". A
  device connection and a preset get "Choose the connection"; the connection
  is no longer on the change form. Not tested.

- A row of "what may be sent" that keeps a chosen connection sends nothing once
  another connection has its name. Not tested.

- The server of new logins is chosen with "New logins go here" on a row of "what
  may be sent" (a connection that is set up); the setting is shown and no longer
  typed. It is refused while a move is under way, and its preview says from where,
to where and what that connection is sent. Not tested.

- A row of "what may be sent" is made by choosing one of the connections that
  are set up, not by typing a name (step nc_0022 adds the column). A row kept
  before is found by its name. A row whose connection is not found says so. Not
  tested.

- Before every login is moved, the preview says what stays: the logins already
  on the server and those already moving; the confirmation says the old server
  keeps each login until the new one has it (J78). Not tested.

- A customer changes their own Wi-Fi in the portal (J26): two switches, both
  off; nothing is kept that can't go to the device now (D-1430; step nc_0021
  holds what was kept before); so many changes a day, one open change; a
  message to the customer; a colleague's change is not marked as the
  customer's (D-1431). Not tested.

- A device that called in declares its moves and who writes them; a move of logins ends by its declared step (not tested).
- After a login changed hands the sessions are asked once more, after "Minutes a
  sign-in may take to be reported" (30), and those begun before the new password
  was taken are ended (D-854, not tested).

- A login that changes hands is marked on its wish; whoever is signed in is
  ended once the sign-in server took the new password or a refusal, not at the
  press (D-811, not tested).

- The session of a former holder of a service is ended at a take-over.
 (not tested)

- A retired device preset or OLT profile can be brought back (D-703; not tested).
- What non-payers get is changed by its own action, with the count on the message page; those on it move to the new choice.
- Presets and OLT profile sets are retired by a day. Message page: P1 to P8.
- A person marks the routers that take sign-ins; change reasons are sentences; Wi-Fi sits under services in the portal; connections are chosen.
- Message page: the checked list and a speed go with it, no IPv6; every router must be ready and it is asked again as routers are read; rules are chosen, not typed, and have history.
- Message page rules by plan, group, place and service; a customer is sent there only where their router's own rules are read as ready, otherwise refused.
- A watched router behind an ACS has up and down history: up while it reports there within the set minutes.
- A grant says why it cannot be shut.
- Shutting access has its own place beside the ordinary change: it waits only for one on its way and cancels none.
- With the module off the gate lets through only shutting or shortening access from outside; shutting goes past a change that waits or whose answer was lost (not tested).
- Offered from a network device's own record (not tested).
- With the module off, a device can still be taken off a service and received back, also one that had no record (not tested).
- With the module off, access from outside is still shut or shortened; a path the device no longer has is dropped and named (not tested).
- The check before sending is asked while its module is switched off; with this module off, a device it never held stays free (not tested).
- Carries remote access for dotmac-remote-access; what shuts it is kept at the opening and retried (nc_0011). The send gate is the module's own link with the integrator, no longer part of the RADIUS piece (not tested).

- Firmware in bulk (off at the start, its right held by nobody; one device first, a few at a time, stops at a failure) and named OLT profile sets to wish a device from (nc_0009; not tested).

- Blanking keeps only known command words and nothing from inside a quoted text; the original can be taken under its own right, held by nobody (not tested).

- A watched OLT is read for whether it answers (not tested).

- OLT saving isn't held back by a full hourly limit; own ranges empty: only listed ping targets; a list of home devices asks why, kept at most 30 days, and can be taken (not tested).

- Ping and traceroute take public or listed targets only; a list of a home's devices has its own right, is taken as a file and emptied after a while (nc_0008). An OLT is opened by saying nobody else writes it, saved by each place's newest change, limited per OLT and hour. A raw configuration is taken as a file on a kept configuration (not tested).

- OLT: a wish carries the service port; an OLT is written only once opened itself; saved once a run; unsaved shown and raised after a time (nc_0007, not tested).

- A customer device can be asked for its connected devices, a ping and a traceroute; off until turned on, a few an hour (nc_0006, not tested).

- Customer signal is read on a schedule that starts off; a dark port and a weak device raise an alarm. A raw configuration is taken away with its secrets blanked (not tested).

- A server starts at "nothing"; the step down from sending is "Only put back on". Losing a fixed address, delegated range or committed speed counts as harm. A take-over records only a lost earlier try.

- After a person's stop the page shows who waits to be put back on and offers to send only those; a removed routed block counts as harm; an ONT's states are kept as read.

- Putting a login back on where it was switched off from here goes whatever is chosen; a lost answer ends in a change that can be sent again; a login can be given back.

- A login's routed blocks and committed speed go to the sign-in server; only a plain yes says the company charges.

- One send gate for every server and device: nothing until its connection is set to chosen or all; `Stop all sending` stops every road, putting back on included.

- Sending to a sign-in server is written and off: per server nothing, chosen logins or all (right `network_control.sending.change`, held by nobody). A login is taken over before anything is sent to it; non-payment switches off only when allowed and while someone charges; what takes something from a customer is limited over 24 hours; putting back on never waits.

- A change that was not sent no longer blocks its wish, and a refused login change is tried again, waiting longer each time. The fingerprint of a login's written rows is kept and sent back.

- A login's wish carries its speed and addresses. Without both speeds it is not sent as on, and says so. A running session is ended once a new speed or address is taken, for the kinds whose sessions are ended.

- A router's default route proposes what feeds it (not tested).

- Router and OLT configurations are kept when changed and on a schedule, viewed and compared with secret lines hidden; the raw one has its own right, held by nobody, and no page yet (not tested).

- Answers readings of routers for monitoring (`network_observability.reader`).
- A job asks each OLT for unregistered ONTs and reports them at
  `network_control.found_devices`.
- Staff actions on a device: look now, restart, factory reset (shows and checks
  whose it is, asks a reason) and Wi-Fi name; a restart history (`nc_0003`).
  A kind of device with no way to restart records it as planned, not sent.
- Publishes the `.v2` contracts for router logins, sign-in and session reports and ending a session; asks for a login's password once, only for a change that is on its way; plans ending running sessions.
- Router logins: a ``login`` part, planned and never sent (nothing writes to RADIUS yet); per kind of service whether switching off ends the running session. The customer account of a device comes from the service (``network_control.service_account``).
- A customer sees their own device in the portal and gives its Wi-Fi name and password, when whoever gave it out said the customer account (not tested).
- A router row's password is kept sealed and handed over by reference; it is never kept from a read (not tested).
- A device taken off service is left as it is; its reset happens once it is received back and must be confirmed before anyone else gets it (not tested).
- Other modules answer whether something may be sent (`network_control.may_send`); an OLT change says it is planned and not sent (not tested).
- OLT places (`olt_ont:`): register, move, remove a customer device and set its profiles through the same look, approval and carry-out. No connector writes to an OLT yet (ADR-0077 leaves write commands and lab receipts open), so each change ends "not sent".

- A device taken back loses what was wished for it, waiting changes are withdrawn, and it is reset and confirmed before it is handed out again (not tested).
- Wi-Fi name, key and other device passwords are kept sealed and opened only as they are handed to the queue; a customer's own Wi-Fi change command (not tested).

- Wished, last seen and difference per device part; changes with approval, one device first, stop; a job carries them out (not tested).

- The router, OLT and ACS capability contracts (`capabilities.py`).

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32482276827`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_netctrl` lineage (`nc` revision prefix).
- Owns provider-neutral command intent, approval, dispatch, execution evidence,
  reconciliation and recovery.
- Exposes `versions_dir()` as the public installed-lineage locator.
