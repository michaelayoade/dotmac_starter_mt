# Changelog

## Refused addresses, redirects and a settable wait (unreleased, not tested)

- A refused address says `address_refused`, not that the server was not
  reached. No redirect is followed.

## The typed address is checked (unreleased, not tested)

- D-1872, narrowing: the error service can no longer be on this computer, on a
  link-local or cloud metadata address, or on an address of the app's database or
  cache, and no proxy is read. The manifest says `typed_address`; the old
  one stays in `historical_manifests`.

## 0.1.0a1 (not published)

- The contract claim was empty, so no connector at all could be found while this one was installed (not tested).

- First version. Not tested.
