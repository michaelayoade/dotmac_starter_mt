# Changelog

## 0.1.0a1 (not released)

- Billing's posting role catalogue, version 3, moved here from `dotmac-billing`
  (18 roles, unchanged; `provider_loss` came with version 3), and the words of
  the daily total's message.
- Typed: `CatalogueData` and `RoleData`; `DailyTotalMessage` for the message as it
  travels; `read_daily_total` makes of what came in a `DailyTotalSaid`, or says
  `UnreadableTotal`.
- `read_daily_total` refuses a line that is paid off twice or isn't there, and a
  `may_post_later` that is no yes or no (D-2479).
- What `UnreadableTotal` says holds nothing of the message (D-2492).
- It reads the VAT figures (ten values, a real yes or no, amounts), the totals taken
  back from (whole numbers) and whether a document is booked or taken back. An amount
  is no yes or no, no float and no "NaN" (D-2427).
