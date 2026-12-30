# Changelog

## Unreleased

- Read of devices that called in for the first time
  (`acs.device.registered.v1`, not tested).
- Contract digests follow the network contracts (not tested).

## 0.1.0a1 (unreleased)

- A held order is waiting, never not sent; withdrawal says whether it was in
  time. A fault after an add is settled by the rows. Expiry uses the server's
  clock. The automation preview says a write runs at once.
- A firmware order states how often it is observed (`observe_every_seconds`).
- An automation write with a lost answer puts the old version back over a half
  state, else reports `unknown` with both versions.
- `tls: false` is reported as `plain_tcp_unencrypted` in validation.
- Fixed ACS reads and changes, generated provision script and preset.
- Review of 22 December: a lost link is unknown; done needs the device's own
  answer; typed automation conditions with a counted preview; factory reset and
  firmware are their own capabilities and never wait; no password in scripts or
  in clear; one device per call; bounded time and size.
