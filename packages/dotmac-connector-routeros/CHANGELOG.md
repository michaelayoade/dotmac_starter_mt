# Changelog

## Unreleased

- A rule the router calls invalid is named.
- Reading a setting's rows names what it leaves out of each.
- In an application, a configuration export goes to the integrator's sealed store (not tested).

- A connection may have no address: the call names a device (not tested).

## 0.1.0a1 (unreleased)

- Blocking is its own capability: an entry held by named references, take-over
  only on named lists, active or repaired, single addresses, search over all
  lists. Sessions are matched by id, start and login. Duplicate marks can be
  cleaned up. Plain TCP requires the router's serial number.
- BGP connections follow the router version: our AS is `as` before 7.20 and an
  `instance` from 7.20 (`local.as`, unknown to 7.16.2 and later, is gone).
  RouterOS 6 and unknown versions are refused.
- `tls: false` is reported as `plain_tcp_unencrypted` in validation and in the
  system read. A failed TLS connection is never retried without it.
- Typed RouterOS reads, owned rows, session end and sealed configuration export
  over API and REST.
