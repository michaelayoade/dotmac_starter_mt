# Compatibility: dotmac-connector-app-feed

| Surface | Contract |
|---|---|
| Version | `0.1.0a1` (unreleased) |
| SPI | `>=1.8,<2.0` |
| Modes | `POLL`, capability `app.feed.changes.v1`, declared by the composing app |
| Egress | no provider host; operator-bound TCP network targets (80, 443, 1024 and up) |
| Peer | feed format `1`: the kernel change list plus three response headers |
