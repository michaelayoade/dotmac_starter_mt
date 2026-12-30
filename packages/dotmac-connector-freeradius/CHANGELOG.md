# Changelog

## A flagged clock is said on the report (unreleased, not tested)

- A report read while the sign-in server's clock is off says so; the flag starts
  at 120 seconds. The observation contract changed: a connection needs its test again.

## The three times of a session row (unreleased, not tested)

- `started_at`, `updated_at` and `stopped_at` are passed on, and a row's moment is
  the latest of the three: a stop left on a row used again hid its later updates.
  The observation contract's digest changes; a connection is tested again.

## 0.1.0a2 — unreleased, not tested

- The allowed address range binds the two disconnect ports (udp 3799, 1700) and
  says it is for the routers; the database is named in the sealed line, and a new
  line asks the other stored values again (D-1864; not tested).
- Settings `password_attribute` and `password_op` are now `login_attribute` and
  `login_op`: the old names were refused as secrets (D-1866; not tested).
- `network.sign_in_clients.read.v1`: the names in the `nas` table, read only.
- A row with a negative counter is refused by itself and shown; a row dated
  ahead of now is read when its time has come (not tested).
- A row read again is told apart by the engine's digest of what it was read
  with, so a change of secret names no longer stops the reading (not tested).
- Accounting is read by change, from the ordinary `radacct` table: a session's row is read again when it changes, a window behind the cursor (`reread_window_seconds`, one day) and every open session are read again, `acctuniqueid` is sent as `unique_ref`, a row closed as `NAS-Reboot` is a stop because the server restarted, and a server clock off by more than `clock_off_seconds` is noted on the connection. The cursor's shape changed. Before, the poll named a column that isn't there and read each row once.

- A renamed login keeps our mark on its old name; a host in the address's query is no local server; taking over refuses a login that stands on another named server; `projection.give_back`.

- A routed block may name its metric.

- Only a login marked as Starter's on the sign-in server (`dotmac_login_owner`, see README) is written, under the other writer's lock too, and only while its rows are unchanged (keyed MAC, secret `row_key`). `projection.take_over` adopts rows that already are as wished. Passwords are compared in memory; a message page keeps the held one. TLS or nothing for a server elsewhere; no statement values in errors. Cancel writes nothing.

- Serves `network.access_projection.v2`, `network.access_observation.v2` and
  `network.session_disconnect.v2`, whose schemas the platform publishes. The
  `.v1` ids are no longer claimed.
- The password fetch over HTTP, its two settings and its token are removed.
- The application may bind the password fetch in the same program
  (`dotmac_integration.owner_secrets`); needs an integration release with it.

## 0.1.0a1 — unreleased

Not published; no release run, no peeled tag. Held back in
`.github/release-connectors.json`; not pinned into `dotmac_integrator`'s
dependencies.

- Adds PROVISION `network.access_projection.v1`: incumbent-exact rendering of
  `radcheck`/`radreply`/`radusergroup`, advisory-locked delete-and-insert,
  read-back verification with the password compared by presence only, one
  single-use secret fetch per enabled apply, rename handled as old-login
  deletion in the same transaction.
- Adds POLL `network.access_observation.v1`: dual-stream
  `radpostauth`/`radacct` cursor with stable row fingerprints; junk rows are
  skipped but never stall the cursor.
- Adds PROVISION `network.session_disconnect.v1`: stdlib RFC 5176
  Disconnect with response-authenticator verification, gated on SPI 1.7
  bound network targets before any I/O.
- Claims Sub's three published contract digests exactly.
