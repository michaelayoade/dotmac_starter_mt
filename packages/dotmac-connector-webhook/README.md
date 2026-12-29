# dotmac-connector-webhook

Tells one outside address about one event: `records.tell.v1`, a signed `POST`
over TLS. It keeps nothing and decides nothing about what is sent.

The receiver checks `Webhook-Signature` (HMAC-SHA256 of
`<Webhook-Timestamp>.<body>` with the signing secret, hex, after `v1=`) and
ignores a `Webhook-Id` it has already taken.

`0.1.0a1` is declared but unreleased.
