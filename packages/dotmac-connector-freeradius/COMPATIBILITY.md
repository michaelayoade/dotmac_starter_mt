# Compatibility

`dotmac-connector-freeradius 0.1.0a2` implements dotmac-integration SPI
`>=1.7,<2.0` under connector key `freeradius`, in PROVISION and POLL modes.

| capability | modes |
|---|---|
| `network.access_projection.v2` | PROVISION |
| `network.access_observation.v2` | POLL |
| `network.session_disconnect.v2` | PROVISION |

The contracts and their schemas are published in
`dotmac_network_control.capabilities`; the claimed digests are in `plugin.py`.
The `.v1` ids of 0.1.0a1 are gone: their schemas are not held here.

It declares the secret bindings `freeradius_dsn`, `row_key` and `other_dsns`,
no fixed egress host (only the server set on the connection is reached, another
machine only over TLS with a checked certificate), and an SPI 1.7 fleet
ceiling of UDP 3799 and UDP 1700. Disconnect endpoints outside the
installation's bound network targets are refused before any packet exists.

The public Python surface is `MANIFEST`, `PLUGIN`, `FreeRadiusConnector`,
`FreeRadiusProvisioningHandler`, `FreeRadiusPollHandler`,
`FreeRadiusPollError`, `render_projection`, `rows_match`, `RenderConfig`,
`RenderRefused`, capability/connector constants and `__version__`.
