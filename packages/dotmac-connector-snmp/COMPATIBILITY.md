# Compatibility: dotmac-connector-snmp

| Surface | Contract |
|---|---|
| Version | `0.1.0a1` (unreleased) |
| SPI | `>=1.9,<2.0` |
| Modes | `REQUEST`, capability `device.snmp.read.v1` |
| Egress | no provider host; operator-bound UDP network targets (161, or 1024 to 65535); never this computer, link-local, a cloud's own address or one of the app's services |
