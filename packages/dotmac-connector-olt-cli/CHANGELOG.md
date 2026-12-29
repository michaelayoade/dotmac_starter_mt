# Changelog - dotmac-connector-olt-cli

## Device CLI through its front door (unreleased, not tested)

- Imports only; behaviour unchanged.

## Unreleased

- A busy OLT answers "busy", no longer "unavailable", so it is never taken as not reached (SPI 1.10; not tested).
- A writer is proven by exact model and version, and the device is asked which it is before anything is written (not tested).

- `olt.ont.change.v1`: register a customer device with its service port and save, with a second login. No model has a proven recording, so every change is refused and nothing is written (not tested).

- In an application, a configuration export goes to the integrator's sealed store (not tested).

- A connection may have no address: the call names a device (not tested).

## 0.1.0a1 - UNRELEASED

- A missing optical value is reported as `not_readable`, never as none.
- Four read capabilities over one SSH session each; configured host key
  required; profile algorithms only; session slots from a host lock store.
- Configuration export to a host-supplied sealed store.
