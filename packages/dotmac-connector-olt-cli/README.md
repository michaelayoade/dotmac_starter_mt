# dotmac-connector-olt-cli

Fixed reads from an OLT over SSH, for the Dotmac integration plane. It changes
nothing on a device and accepts no command text.

| Capability | Payload | Result |
|---|---|---|
| `olt.ont.list.v1` | `port` | the ONTs registered on a port |
| `olt.ont.read.v1` | `ont`, `parts` (`detail`, `optical`, `service_ports`) | one ONT, one login; each part says whether it was readable |
| `olt.ont.discovered.v1` | none | ONTs found and not registered |
| `olt.profile.list.v1` | `kind` (`line`, `service`) | profile table |
| `olt.config.export.v1` | none | receipt only: `reference`, `sha256`, `bytes`, `lines` |

`urgency` is `interactive` (default) or `background`. A background read never
waits and leaves the reserved session free.

Configuration: `address`, `port`, `username`, `host_key` (the server's public
key line; there is no trust on first use), `vendor`, `model`, `firmware`,
`limiter_key` (one per device, shared by everything that logs in to it),
optional `session_limit` (lowers the profile's limit), `wait_seconds`,
`connect_timeout_seconds`. Secret: `olt_password`.

## Session limit

The host passes `OltCliPlugin(store_factory)`, one lock store per lease, shared
by every process. The entry-point `PLUGIN` has none and refuses every read.

## Configuration export

The export holds the device's secrets. The host passes
`OltCliPlugin(store_factory, export_sink=...)`; the sink stores the bytes sealed
and returns a reference. The configuration is in no answer, log or error.
Without a sink the request is refused before login. An export that does not end
with the device's `return` line is stored nowhere.

## Unproved reads

No recording of the real command exists for these; they rest on sample layouts:

- ONT port list on MA5608T
- ONT detail on MA5800 (on MA5608T only the by-serial layout, without its serial line)
- optical levels, both models, in the interface form
- service ports for one ONT, both models (the sample lists a whole port)
- line profiles and service profiles, both models
- new ONTs, both models
- configuration export, both models
- any firmware other than V800R013 and V100R019

## Not here

Changes, ZTE, and any command not listed above. Command
text, prompts and parsers live in `dotmac-device-cli`, proven on invented
replies only.
