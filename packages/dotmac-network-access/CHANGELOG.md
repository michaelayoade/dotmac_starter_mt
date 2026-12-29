# Changelog

## Steps say `public` (unreleased, not tested)

- D-2444: nac_0005 and nac_0009 named `tenants` or `parties` without a schema, which
  holds only while `public` comes first. Corrected in place: never released.

## Sessions say what is counted (unreleased, not tested)

- A login says when it was made; a report is saved before the reading place
  passes its moment (nac_0010, not joined yet).
- The list of sessions shows the sign-in connection, and whether the readings are
  counted or why not.

## Why a report may not be counted (unreleased, not tested)

- A kept report says `clock` where the server's clock was off, and `start` where it
  was placed by a rule that proves nothing (step nac_0010).

## One counting connection per access server (unreleased, not tested)

- Each sign-in connection keeps its own sessions; none is matched with another's.
  One connection counts each access server, the first that reports it; a person
  can move it from now on, and nothing dated in the minutes set counts (nac_0009,
  only adds).
- A session is found by eight rules; an unsure start withholds its first counter.
- A stop dated before the start is a new start that counts nothing (D-2019).
- Online over every connection, unless another surely has its stop.

## A session two sign-in servers hold is counted once (unreleased, not tested)

- D-1991: a report over one sign-in server of a session another one holds, over
  or further on, begins no second session.
- D-1992: a late stop from the former server, behind on its counters, does not
  close the session that runs on the new one.

## A session taken as over goes on under another id (unreleased, not tested)

- D-1922: a session with no stop (silent, or ended by hand) that is then
  reported under another id of the sign-in server, with the same login, number,
  server and start, a newer report and counters not gone back, is that session
  and runs again. Before, what it used from then on was counted nowhere.
  **Money:** more use is counted, once. No step.
- D-1975: the old row of such a session, closed days after it ended with its
  old duration, is a report of no session and is not counted again.
- D-1976: a session that moves to a second sign-in server is that session also
  where its number was used on that server before. Before, a second one was
  begun and its use counted twice.

## A running session whose id changes stays one session (unreleased, not tested)

- D-1918: a newer report under another id of the sign-in server, with the same
  login, number, server and start and counters not gone back, is the running
  session. Its use is counted once (before: ended, and a second one begun with
  the same counters). No step; nothing kept changes.
- The session is known by the new id from then. The old row, behind on its
  counters, is a report of no session: it neither closes the running one nor
  counts again, also when closed days later (D-1923).

## A late report of a session nobody saw is kept as its own (unreleased, not tested)

- D-1616: a report that names the sign-in server's own id, of a session never
  seen, from before a newer one began on its number, makes a session that is
  over already. Its use counts once, under its own name; the running one is not
  touched. A report from after the newer one began stays a report of no session.
  A session is not opened again once another began under its number. No step;
  nothing kept before changes. A month invoiced already follows usage's rule
  for late use: it is shown as differing, not charged by itself.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: retire. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.

## Reports of no session are said (unreleased, not tested)

- A list "Reports of no session" (right: read sessions) and a line in App health
  per sign-in connection (D-1616). Nothing is counted. The line counts the last
  days set (`sessions.unmatched_report_days`, 7 at the start, 1 to 90); an index
  for both (nac_0008).

## Reports keep their sign-in connection (unreleased, not tested)

- A kept report says which sign-in connection it came through (D-1602): a report
  of no session is no longer counted as use, and a silent session is ended when
  others report over its own connection. Reports kept before stay as they were.

## Searches by a service's keys (unreleased, not tested)

- The customer search by login moved to services: `services_by_login` and `READ` are given by `dotmac_network_access`; the module no longer needs services or customers for it (not tested).

## A silent link is not a session over (unreleased, not tested)

- D-1443: a silent session is ended only where its own server connection, not
  only its address, reported others.

## Unreleased

- `kept_sign_in`: the one rule of what is stored of a refused sign-in, used by the record and by the list that reads it (D-1547, not run).
- A list of refused sign-ins (nac_0007, an index). Of an attempt not accepted, a
  dialled name that is no login here is no longer stored in this module (D-1529,
  not run). Names stored before stay, and no page shows them.

- A handed-over login asks whoever speaks to the network to end the former
  holder's session once the new password is there, and says when nothing here
  can (D-811, D-812, not tested).

- `end_sessions` for a service that changed hands (`network_access.end_sessions`).

## 0.1.0a4 — unreleased

- An access server link is retired by a day; refused while sessions run on it.
- A NAS can be linked to its sign-in server from a list and form (not tested).

- A password may be fetched once for each waiting change of a decision (`<decision>#<change>`).

- A login keeps no customer of its own: a customer sees it through their
  service once it has started and until it ends, and a service that changes
  hands gets a password nobody knows (not tested).
- Sessions have a read-only screen drawn from their definition.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32482597512`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_netaccess` lineage (`nac` revision prefix).
- Owns provider-neutral access projections, authentication/accounting
  observations, sessions, reconciliation and drift evidence.
- Exposes `versions_dir()` as the public installed-lineage locator.
