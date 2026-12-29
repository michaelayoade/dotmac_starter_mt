# Changelog — dotmac-connector-mono

## 0.1.0a1 — unreleased

- A new round asks again from three days (a setting, `read_again_days`) before
  the last round began, so a line the bank delivers late is taken; a line read
  again may carry a filled-in category and is still held once (D-2069; not
  tested).
- Says that its own check reads the account: that is the connection test
  (D-1867; not tested).
- Adds product-first Mono v2 transaction polling from ERP's production client.
- Preserves lowest-denomination amounts and provider direction without making
  banking or reconciliation decisions.
- Rejects off-origin or wrong-account pagination before the held API secret can
  follow it.
- The page size says its default (100), and is on the connection form, so the
  connection can be added (D-1865; not tested).
