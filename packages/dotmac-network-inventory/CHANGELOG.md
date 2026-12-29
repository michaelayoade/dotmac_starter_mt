# Changelog

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: retire. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.

## Unreleased (not tested)

- Manage offers the connections that are set up.
- A network device's record offers Watch, Manage and Give an address, where those modules run (not tested).
- A port in use stays with the module that uses it switched off (D-463; not tested).
- Says where sites of given kinds stand, for the coverage answer (not tested).

- A port that a link uses is not retired; the refusal names the link (point `network_inventory.port_use`).

- Sites, ports and VLANs can be retired with a day (ni_0003); what still has something on it is refused.

- A network device can be archived, with a reason (not tested).

- Sites, devices, ports and VLANs are made and changed by form through the module's commands; a site has a map point (not tested).
- List and record pages from definitions of its tables; read and change rights.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32481619155`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_netinv` lineage (`ni` revision prefix).
- Owns managed sites, nodes, interfaces, ports, VLANs, roles/capabilities,
  admission, archive and configuration snapshot metadata.
- Exposes `versions_dir()` as the public installed-lineage locator.
