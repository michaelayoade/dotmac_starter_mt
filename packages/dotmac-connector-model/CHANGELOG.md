# Changelog

## Refused addresses, redirects and a settable wait (unreleased, not tested)

- A refused address says `address_refused`, not that the server was not
  reached.

## The typed address is checked (unreleased, not tested)

- D-1872, narrowing: the model server can no longer be on this computer, on a
  link-local or cloud metadata address, or on an address of the app's database or
  cache, and no proxy is read. `https://`
  to this computer is refused; `http://` to it stays for a developer. The
  manifest says `typed_address`; the old one stays in `historical_manifests`.

## 0.1.0a1 (not published)

- First version. Not tested.
- The monthly limit (in tokens) is the setting `monthly_usage_limit`; the old
  name was refused as a secret, so no connection could be saved (D-1866; not
  tested).
