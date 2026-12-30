# dotmac-connector-routeros

Typed reads and owned rows on MikroTik RouterOS, through the integration SPI,
over the API (8728/8729) or REST (www/www-ssl). No path, command or script is
accepted from a caller.

| Capability | Mode | What |
|---|---|---|
| `router.system.read.v1`, `router.interface.read.v1`, `router.neighbor.list.v1` | REQUEST | state |
| `router.interface.rate.v1` | REQUEST | live rate of one interface |
| `router.session.list.v1` | REQUEST | PPP sessions |
| `router.row.read.v1` | REQUEST | rows of one menu; with a key and values, a preview |
| `router.config.export.v1` | REQUEST | `/export` over SSH into the host's sealed store |
| `router.block.find.v1` | REQUEST | where one address is listed, over all lists |
| `router.block.change.v1` | PROVISION | `block.add`, `block.remove`: one address |
| `router.row.change.v1` | PROVISION | `row.ensure`, `row.remove` (sensitive) |
| `router.session.end.v1` | PROVISION | `session.end` of exactly one session |

## Blocking

`block.add` and `block.remove` take `list`, `address`, `reference` and
optionally `take_unmarked`. The entry carries `<owner_mark>:<ref>,<ref>`: every
reference that holds it. An unblock takes only its own away (`still_held`, with
`held_by`); the entry goes with the last. Three answers: done, `was_not_there`,
`listed_not_ours`. On a list named in `block_lists`, an entry without a comment
may be taken over or removed when the order says `take_unmarked`
(`took_over`, `removed_unmarked`); a commented entry, and any entry on another
list, is never touched. Only named lists can be blocked on.

Blocked means active: a disabled or expiring entry is `repaired` (an expiring
one is replaced, with a moment unblocked). One address, or a range up to
`max_block_addresses`; never `/0` or an address of the router itself. The router
filters by list and address, so a long list is not read.

`block.find` searches the address and the ranges containing it up to
`max_block_addresses`; a wider range made by hand is not found.

## Rows

A change names `resource`, `key`, `values` and `expect` (`"absent"` or current
values). The row carries the comment `<owner_mark>:<key>`; a row without that
mark is never changed or removed. `row.remove` removes every row with the mark
that matches `expect`; `row.ensure` reduces identical copies to one. Entries of
`block_lists` are refused here, and so is a drop or reject rule without a
condition. The menus are in `resources.py`: the thirteen
Sub manages, VLAN, PPPoE server and WireGuard peer. Rule order in a firewall
menu is not managed: a new rule is appended.

BGP follows the router's version, read before the write: before 7.20 our AS is
the field `as`; from 7.20 it belongs to an `instance` (made outside this
connector), which is then required. RouterOS 6 and unknown versions are refused.
`tls: false` is a stated setting per router, never a fallback, and is reported as
`plain_tcp_unencrypted`.

A change is sent once and read back on a new connection. A lost answer is read,
never sent again; `AMBIGUOUS` or `NOT_FOUND` when reading cannot tell. A secret
goes by reference (`{"secret_ref": name}`); when this login cannot see it the result
is `accepted_value_not_checkable`.

A session is named by its number, `session_id`, `started` and login, as the
session read gave them, compared right before. `started` comes from the router's
own clock and the session's uptime, never from the worker's clock.
`session_already_gone` is said only when the router shows nothing of that
session. A partial match, a start that differs or a clock that cannot be read is
`AMBIGUOUS session_unknown`, and nothing is ended.

## Who answered

TLS is the default. The certificate verifies for the configured name against the
system or `ca_certificate`, or its SHA-256 equals `certificate_fingerprint`.
Nothing is sent otherwise and no setting turns the check off. `tls: false` is
accepted only towards a private address: the password then travels readably.
It then requires `serial_number` (the board's serial, or the system id of a
virtual router), compared after login. That catches a wrong address; it is not
proof, and is reported as `serial_is_not_proof`.
The SSH export needs `ssh_host_key`; there is no trust on first use.

## Configuration

`address` (numeric), `transport` (`api`, `rest`), `username`, `owner_mark`;
optional `port`, `tls`, `certificate_fingerprint`, `ca_certificate`,
`server_name`, `connect_timeout_seconds` (10), `read_timeout_seconds` (30),
`operation_deadline_seconds` (120), `ssh_port`, `ssh_username`, `ssh_host_key`,
`export_show_sensitive` (false), `serial_number`, `block_lists` (none),
`max_block_addresses` (1), `change_wait_seconds` (30),
`session_start_tolerance_seconds` (30). Secrets: `router_password`, `router_ssh_key`.

## Tests

`pytest packages/dotmac-connector-routeros/tests` uses an in-memory router and
local TLS listeners. `tests/chr/run.sh` runs a real RouterOS CHR (MikroTik's
free licence, no account; 7.24.8 arm64) under qemu in Docker: every menu on
both transports, a real PPP session, certificates, logins and the export.

## Limits

- One change per router across processes is the engine's job; this package
  guards only its own process.
- The export goes to an `ExportSink` the host supplies; the entry-point plugin
  has none and refuses.
- Not proved: a physical router, RouterOS 6, a `routerboard` answer, an SSH key
  login, export with a restricted login.
