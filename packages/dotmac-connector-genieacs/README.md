# dotmac-connector-genieacs

Fixed reads and changes against a GenieACS TR-069 server, through the
integration SPI. There is no operation that sends a task, path or query written
by a caller.

| Capability | Mode | Operations |
|---|---|---|
| `acs.device.find.v1` | REQUEST | by serial number or device id, exact match |
| `acs.parameter.read.v1` | REQUEST | named values; `wished` gives a preview |
| `acs.task.read.v1`, `acs.fault.read.v1` | REQUEST | waiting tasks, fault codes |
| `acs.automation.read.v1` | REQUEST | is the generated script current |
| `acs.device.change.v1` | PROVISION | `parameters.set`, `object.add`, `object.remove`, `device.reboot` |
| `acs.device.factory_reset.v1` | PROVISION | `device.factory_reset` (sensitive) |
| `acs.device.firmware.v1` | PROVISION | `firmware.download` (sensitive) |
| `acs.automation.change.v1` | PROVISION | `automation.put`, `automation.remove` |

The owning module declares these contracts; the two sensitive ones are separate
so that it can permit, limit and pause each. A step's `input` repeats its
`endpoint_code` as `operation`, because `observe` and `cancel` receive the input
only. A device or serial number names exactly one device: `*` and `/.../` are
refused, and an answer naming another device is refused.

## Results of a change

| Result | Meaning |
|---|---|
| `SUCCEEDED` | the device confirmed it, read from the device for this order |
| `SUCCEEDED`, `accepted_value_not_checkable` | the device took a password; it cannot be read back |
| `TERMINAL` | the device (a `cwmp.9xxx` fault) or a check said no; no task of ours remains |
| `RETRYABLE` | not sent, or withdrawn before it could run |
| `PENDING` | waiting for the device |
| `AMBIGUOUS`, `NOT_FOUND` | it may have happened; only reading tells |

A dropped link or a session timeout is unknown, never refused: the task and its
fault are removed so that the server does not send it again. The server's stored
copy is never a confirmation. Ordinary values may wait for an offline device
(`compared_with: stored`); passwords, factory reset and firmware never wait, and
objects are not added or removed on stored data.

## Passwords

`parameters.set` takes them only in `set_by_ref`:
`{"path", "secret_ref", "type"}`, resolved from the request's secrets. A hidden
name in clear (`set` or `expect`) is refused. A generated script holds none:
a password per device needs a contract through which the server asks the host
at the device's session (a GenieACS extension backed by the owning module).
Nothing provides that yet.

## An order the server holds

An order the server queued is `waiting_for_device`, never "not sent", so it is
not ordered twice. Factory reset, firmware and password writes expire at the
server after 30 seconds. Cancel answers whether it was in time: cancelled,
`withdrawn_too_late` or `too_late`. An expired order whose device never
connected is `expired_not_run`.

An object added before a fault is never a refusal: the rows are read
(`added_with_fault`, `half_done`).

## Automation

`settings` is `{"name", "events", "weight", "match", "values"}` with at most one
event. `match` is `{"all_devices": true}` or typed `manufacturer`, `oui`,
`product_class`, `tag`; no free condition. `automation.put` states
`expect_state` and `expect_devices` (both given by the read), and
`confirmed_devices` when the count is above `automation_device_limit`. A script
without `automation_prefix` in its name, or made by hand, is taken over only
with `replace_hand_made: <name>`. If a matching device was served before the
write and is not after it, the old script and preset are put back.

A write whose answer is lost is read. The old version is put back only over a
half state of this order's two writes (`half_written_restored`); otherwise the
result is `unknown`, with `previous_version` and `wished_version` named as
digests, for a person or `observe` to settle.

## Firmware

`firmware.download` names a file the server holds with its `sha256`; its record
must be a firmware image for the device's maker (OUI), product class and the
wished version. The file is read from `file_server_port` to check the checksum.

The order states `observe_every_seconds`: the caller will observe it that often.
It is refused above 60 or above a fifth of `server_retry_delay_seconds`
(GenieACS `cwmp.retryDelay`, default 300). GenieACS 1.2.13 has no setting that
stops the repeats for one task: a task `expiry` does not end its fault's
retries (tested). Only an observer that removes the fault does.

## Configuration

`address` (numeric), `port`, `tls`; optional `server_name`, `ca_certificate`,
`username` (password is the `acs_password` secret), `connect_timeout_seconds`
(5), `read_timeout_seconds` (30), `connection_request_timeout_seconds` (3),
`operation_deadline_seconds` (120, below the engine's claim),
`max_response_bytes` (8 MiB), `queued_change_seconds` (1800),
`file_server_port`, `max_file_bytes` (128 MiB), `automation_prefix` (none:
automation changes are refused), `automation_device_limit` (1),
`server_retry_delay_seconds` (300, keep it equal to the server's),
`hidden_parameter_suffixes` (only adds to the built-in names). The operator
binds network targets; loopback, link-local, metadata and, without TLS, public
addresses are refused.

## Tests

`pytest packages/dotmac-connector-genieacs/tests` runs against a stand-in.
`tests/acs/run.sh` starts GenieACS 1.2.13, MongoDB, its file server and two
simulated devices (`genieacs-sim`, MIT, patched: connection requests, Reboot,
FactoryReset, Download with failures, unreadable passwords, factory values, a
lost link) and runs everything.

## Limits

- **A failed download is still repeated** if the caller breaks its promise to
  observe: the connector cannot schedule its own observation.
- One change per device across processes is the engine's job (one concurrency
  key per device). The connector only guards within its own process.
- A second change to a device with one waiting is not sent until that one runs
  or expires.
- An automation write is checked only when a matching device answered before it
  (`device_service_checked`); a restore that needs the server again can itself
  fail (`restore_failed`).
- The engine's secret name list does not include `KeyPassphrase` or
  `PreSharedKey`: a clear value is refused here, after the engine stored it.
- A reboot or firmware change that is never seen stays unknown.
- TLS with `server_name` or `ca_certificate` is not proved against a server.
