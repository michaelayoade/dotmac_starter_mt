# Changelog

## Refused addresses, redirects and a settable wait (unreleased, not tested)

- A refused address says `address_refused`, not that the server was not
  reached. No redirect is followed.

## The typed address is checked (unreleased, not tested)

- D-1872, narrowing: the mail server can no longer be on this computer, on a
  link-local or cloud metadata address, or on an address of the app's database or
  cache, and no proxy is read. The manifest says `typed_address`; the old
  one stays in `historical_manifests`.

## 0.1.0a1

- Mailboxes on a Mailcow server (`mail.account.v1`): make, set the first
  password, suspend. Not tested, and not tried on any server.
