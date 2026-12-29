# Device connector sources

Read at Dotmac Sub `7bd1db385`. Design: the device connector design of
22 December 2026 (ACS, OLT CLI, RouterOS). ERP has no code that talks to these
devices.

| Kind | Sub source | Starter package |
|---|---|---|
| OLT CLI | `app/services/network/olt_ssh.py`, `olt_ssh_session.py`, `olt_ssh_diagnostics.py`, `olt_ssh_ont/autofind.py`, `parsers/templates/huawei/` | `dotmac-connector-olt-cli`, readers in `dotmac-device-cli` |
| RouterOS | `app/services/nas/_mikrotik.py`, `_mikrotik_vlan.py`, `router_management/sot_policy.py`, `config_export.py` | `packages/dotmac-connector-routeros` |
| ACS | `app/services/genieacs_client.py`, `tr069_presets.py`, `tr069_provisions.py`, `docker/genieacs/provisions/bootstrap.js` | `dotmac-connector-genieacs` |

Kept from Sub: the request shapes, delivery by connection request, the queue
limit and task expiry, and matching an identical waiting task instead of adding
one. Not kept: guessing a device by serial suffix, guessing a value type from
its path, replacing another waiting write, deleting other tasks by age, and free
editing of presets and scripts.

OLT replies under `dotmac-device-cli/tests/transcripts` are written by hand in
the layout of Sub's fixtures, with invented serials, names and ports. No
recording or captured value was copied.
