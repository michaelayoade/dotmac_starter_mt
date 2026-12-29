# Changelog

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: retire. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.

## 0.2.0a1 — unreleased

- The neighbours point says who sees what it answers: the reported link's own right (D-1358).
- Needs kernel 0.1.0a115: its definitions and pages use parts first in that kernel; `conflict_savepoint` comes from `dotmac_kernel.transactions` (not tested).
- A worked-out path is retired by a day.
- Answers which devices a device feeds, for outages (not tested).
- A list of paths between two devices, worked out from the links on asking (not tested).

- A declared link names the port at each end (nt_0003), and a port it uses cannot be retired.

- "Feeds" says which end of a link feeds the other; the devices' reports are proposed daily and a person confirms (not tested).

- A link says its direction when declared; monitoring reads what feeds a device (not tested).

- Links have screens drawn from their definition: declare and withdraw.

- Replace domain computation with a private batched Rust extension behind the existing Python API.
- Ship a platform-specific CPython wheel and a complete locked native source archive.
- Keep authorization, persistence, transactions and audit with their existing Python owners.


## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32481951010`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_nettop` lineage (`nt` revision prefix).
- Owns declared/observed network links, forwarding resolution, paths,
  reachability and rebuildable topology projections.
- Exposes `versions_dir()` as the public installed-lineage locator.
