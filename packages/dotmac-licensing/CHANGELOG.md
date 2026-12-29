# Changelog — dotmac-licensing

All notable changes to the `dotmac-licensing` distribution. This package follows
[Semantic Versioning](https://semver.org). Pre-1.0 (`0.x`, incl. this alpha) the
surface is still settling — a `0.MINOR` bump may carry breaking changes, each
called out here.

## Licence pages and signer (unreleased, not tested)

- The operator asks on the Licences page; `signer` checks the approver again and
  issues or withdraws with a key the web app cannot open. Migration `li_0002`.

## 0.1.0a2 — 2026-09-19 — prepared, unreleased (no tag, not on the index)

**Database catalogue contribution.** The manifest now declares
`database_catalog=` (`ModuleDatabaseCatalogContributionV1`) at lineage head
`li_0001_licensing`, covering all six tables. Every column fact (Postgres type
identity, nullability, generation, default expression) was captured from an
actual PostgreSQL 16 observation
(`dotmac_kernel.database_catalog_comparator.observe_postgres_tables_columns`)
against this module's real composed migration graph, then self-verified with
`compare_module_database_catalog` (zero drift) before being frozen here — none
of it was hand-derived from reading the migration source. The `dotmac-kernel`
floor moves to `>=0.1.0a100`, the release that first published
`dotmac_kernel.product_database_catalog`, which this manifest now imports.

**Public typed READ contracts.** `list_licences` over a closed page-bounded
`LicenceFilter` answering `LicenceSummary` rows (not `LicenceView`, which
carries every issuance in the lineage and would be a nested page per row);
`signing_keys`; `revocations`; `revocation_lists` and `latest_revocation_list`;
and `issuance_handoff`.

`signing_keys` returns key IDs and statuses and **no material of any kind** —
public included. The public half is real and must be distributed, but through
`build_keyring`, which is a protocol artefact a deployment verifies with. Putting
it on a screen's contract would make every future surface a place key material
can appear by accident. The private half still has no column anywhere here.

`issuance_handoff` is the Integrator boundary as a type: the envelope, digest and
signing key ID on the way out; acknowledgements and the digests they named on the
way back. `AcknowledgementState` is deliberately not a delivery state —
`awaiting` means nothing was reported, which is not "undelivered", because a
deployment can apply a licence and never report. There is no attempt count, retry
outcome or connection reference, and a test refuses one.

**Version prepared.** The `0.1.0a1+dev` local-development marker is removed;
the package now declares `0.1.0a2`. This is a prepared release candidate only —
publication happens through a separate, later `workflow_dispatch` of
`release-module.yml`.

## 0.1.0a1 — 2026-08-19

First release. Product-first extraction of the vendor control plane's issuer-side
`licensing/` service (ADR-0057 § 2).

### Added

- `mod_licensing` — `signing_keys`, `licences`, `licence_issuances`,
  `licence_acknowledgements`, `revocations`, `revocation_lists` on the platform
  plane. Lineage root `li_0001_licensing`, which verifies
  `idempotency_ledger.v1` and `platform_audit_log.v1` before any DDL of its own.
- Issuance that signs the payload **once**, registers every signer's public half
  first, and round-trips the envelope through the pinned kernel verifier before
  recording anything.
- Rotation overlap as a **sequence** of signers rather than a mode flag.
- The full version lifecycle — issued, active, suspended, reinstated, revoked,
  expired, replaced — with optimistic concurrency on every transition.
- Acknowledgements checked against an issuance this module actually produced, and
  refused otherwise.
- Lineage revocation with the `generation` recovery path, and immutable published
  revocation lists enforcing the cumulative superset rule.
- `inspect_issued_envelope` — a typed inspection API that returns a verification
  failure as an answer rather than raising.

### Deliberately NOT included

- **Any `LicenceSigner` implementation.** A signer in a shared library is a
  default that ships. Custody belongs to the product (ADR-0009).
- **A `cryptography` dependency.** This package signs nothing.
- **The delivery half** — `transport.py`, `delivery_models.py` and the delivery
  portion of `projection.py` (roughly 1,600 LOC of the source). Transport,
  connection refs, attempt counters, retry outcomes and error codes are the
  Integrator's (ADR-0024, hard rule 28).
- **The deployment-credential/admission half** (`credentials.py`,
  `admission.py`). That went to `dotmac-deployment-control` (ADR-0057 § 3): a
  licence *names* a deployment, it does not *enrol* one.

### Changed from the source implementation

- `customer_ref` becomes an opaque `subject_ref`; `allocation_id` and the
  contract linkage become opaque `allocation_ref`/`agreement_ref` with no foreign
  key. ADR-0006 D1 forbids the cross-lineage FK, and a licence must stay
  verifiable after the allocation's retention has passed.
- `IssuanceStatus` gains the five states beyond `issued` the source deferred to
  its projection slice, so a licence's standing is answerable from the issuance
  itself rather than from a delivery record.
- Acknowledgements are validated against the issuance before being stored. The
  source recorded them and matched afterwards.
- The revocation-list superset check reads the previous **published** list's own
  payload rather than recomputing from the table — recomputing compares a set
  with itself and makes the guard vacuous.
- Append-only is enforced by trigger on all three evidence tables against every
  role including `app_admin`, not by withholding grants from the online role
  alone.
