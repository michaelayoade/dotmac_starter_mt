# Compatibility: dotmac-connector-routeros

| Surface | Contract |
|---|---|
| Version | `0.1.0a1` (unreleased) |
| SPI | `>=1.7,<2.0` |
| Modes | `REQUEST`, `PROVISION` |
| Egress | no provider host; operator-bound TCP network targets (22, 80, 443, 1024 and up) |
| Devices | RouterOS 7 (tested on CHR 7.24.8) |
| Requires | `paramiko` 3.4 or later in the 3 series |
