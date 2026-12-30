# Changelog

## A moved customer's open request can end (unreleased, not tested)

- D-1931: step `rm_0006_request_ended` lets the table take "ended"; before it the
  whole move failed on PostgreSQL. No row is rewritten.
- D-1944: the move is a declared step of the request that nobody is offered;
  before it the status guard refused "ended".

## Template-studio asked at its front door (unreleased, not tested)

- Functions by name instead of the module. No behaviour change.

## The sales link gives by declared points (unreleased, not tested)

- Switched off, it links nobody and offers nothing; loading the file switches nothing on.

## Customer accounts are asked of customers (unreleased, not tested)

- Same rows as before; no table of customers is read here any more.

## A shut portal is said before anybody is let in (unreleased, not tested)

## Party is used by its front door (unreleased, not tested)

- What this module takes from Party (the openers' rights) comes from `dotmac_party` itself.

## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).
- D-1456: the pages that look for doubles or change a party look up the party's opening rights.

## A refusal is said, not "something failed" (unreleased, not tested)

D-1356: sentences for a person are a `Refused...`, a kernel refusal too; the
module's other bare errors are faults and start "fault: ".

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `401f0006` by release run
`32473795086`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- The manifest and package declare `party`, which the module imports (not tested).
- Extracted Sub's reseller account, user-binding, hierarchy and lifecycle
  behavior behind opaque collaborator references.
- Added immutable least-privilege authority revisions, cycle-safe hierarchy
  changes, idempotent member/customer bindings and provider-neutral lifecycle
  outbox facts.
- Added the tenant-only `rm` lineage with forced RLS in `mod_reseller`.
