# dotmac-posting-contracts

What one application needs to read another's financial facts without installing
the module that makes them (D-2253): data only, no table, page, setting or
manifest, and no import of the kernel, an application or a module.

- `dotmac_posting_contracts.billing`: the roles Billing's facts name, with their
  keys, account classes and VAT mark (`catalogue_data()`). Billing owns what
  they mean; Accounting owns the format and its check.
- `DAILY_TOTAL_WORDS`: the words of the daily total's message, each marked
  content or not. An application that receives another word keeps the whole total.
- `DailyTotalMessage`: the message as it travels. What comes in is an `object` until
  `read_daily_total` has made of it a `DailyTotalSaid`, what a booking reads.
- `CATALOGUES`: every owner of the package with its `catalogue_data`.

A released role never changes. Anything else is a new role under a new version
(`SINCE`), and `released.changed` compares each released version with its
fingerprint (`RELEASED`). The receiving application is upgraded before the
sending one.

Accounts are set by the receiving company alone; nothing here names one.
