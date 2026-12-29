# Changelog

## 0.1.0a1 (unreleased)

- 0.1.0a2 answers vehicle.tracking.positions.v1; 0.1.0a1's manifest is kept.

- Add fixed provider health, device lookup, latest-position and bounded-history
  REQUEST capabilities.
- Add lazy Traccar session authentication, connection-isolated cookie reuse and
  one bounded 401/403 re-authentication replay.
- Add strict position/device normalization and value-free error classification.
- Declare exact private Traccar egress and two logical secret bindings.
