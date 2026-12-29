# Posting contract sources (dotmac-posting-contracts)

As of 29 December, at Starter ede9fc5996.

The one source is `dotmac-billing`'s `posting_catalogue.py` (role catalogue,
version 3, 18 roles) and the field list of its daily total feed
(`daily_total_feed.py`). Both are moved, not copied; their tests stay with
Billing.

ERP and Sub were not read for this move. That is a statement about this
inventory, not about their designs; their own posting code is inventoried in the
dossiers of `dotmac-billing` and `dotmac-accounting`.
