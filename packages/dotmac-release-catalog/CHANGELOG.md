# Changelog — dotmac-release-catalog

All notable changes to the `dotmac-release-catalog` distribution. Pre-1.0 the
surface is still settling; the top-level `dotmac_release_catalog` namespace is
the stable one.

## Unreleased

**`Versions`.** The list of published container images a deploy screen offers
and adds to (not tested).

## 0.1.0a6 — 2026-11-22 — prepared, unreleased (no tag, not on the index)

**`AttestationKind.DEPLOY_UNIT = "deploy_unit"`.** A new attestation kind for the
deploy contract a product revision declares. Like every other attestation it is
held and never fetched: the row records the descriptor's URI and the sha256 of
its exact bytes, and a consumer fetches, verifies and parses through its own
transport (ADR-0009). Additive only; no existing kind, column or index changes.

**`AttestationKind.PRODUCT_SPEC = "product_spec"`.** The Foundation `product.toml`
at the revision, held and never fetched, with the same row shape (URI, sha256 of
the exact bytes). The existing unique on (artifact, kind, digest) already allows
one row per document path. Additive only. `ATTESTATION_KINDS` now has eight
members.

No migration: `attestation_kind` is a plain `String(40)` column with no CHECK constraint, so the lineage head stays at
`rl_0002_db_catalog_attestations`.

**Version prepared.** The package declares `0.1.0a6`. Preparation only;
publication happens through a separate, later `workflow_dispatch` of
`release-module.yml`.

## 0.1.0a5 — 2026-09-19

**Database catalogue contribution.** The manifest now declares
`database_catalog=` (`ModuleDatabaseCatalogContributionV1`) at lineage head
`rl_0002_db_catalog_attestations`, covering both tables. Every column fact
(Postgres type identity, nullability, generation, default expression) was
captured from an actual PostgreSQL 16 observation
(`dotmac_kernel.database_catalog_comparator.observe_postgres_tables_columns`)
against this module's real composed migration graph, then self-verified with
`compare_module_database_catalog` (zero drift) before being frozen here. No
`dotmac-kernel` floor change: the already-declared `>=0.1.0a100` (needed for
the existing typed attestation writers' `product_database_catalog` import)
already covers this manifest's identical new import.

**Public typed READ contracts** (`dotmac_release_catalog.facts`): `list_artifacts`
over a closed, page-bounded `ArtifactFilter`; `get_artifact` returning an
`ArtifactDetail` with its attestation history and owner-derived permitted
actions; `artifact_attestations`; and `preview_publication`, which runs the same
identity validators `publish_artifact` runs and answers as a READ.

Every read answers in frozen dataclasses, never in ORM rows: a surface handed a
session-bound `ReleaseArtifact` holds an object that lazy-loads on attribute
access and expires with the transaction, which turns a template into a query
planner.

What the module DERIVES — `evidence_state`, `attested_kinds`,
`permitted_actions`, a publication verdict — appears on no input type, so a
caller has nowhere to assert it. `EvidenceState` deliberately reports
`signature_recorded` and never "verified": this module does not fetch an
attestation URI (ADR-0009), so it cannot know that one validated.

**Version prepared.** The `0.1.0a4+dev` local-development marker is removed;
the package now declares `0.1.0a5`. This is a prepared release candidate only —
publication happens through a separate, later `workflow_dispatch` of
`release-module.yml`.

## 0.1.0a4 — 2026-08-15

**The persistence plane is now declared correctly.** This module always built
control-plane tables — no `tenant_id`, no RLS, grants to `platform_api` and
`app_admin`, `REVOKE ALL` from `app_user` — but the manifest declared them under
`tables=`, the TENANT slot. No DDL changed; the declaration did.

The mismatch mattered: ADR-0023 § 2 makes the plane declared and never inferred,
and the live-catalog gate holds each plane to its own contract, so these tables
were being audited against the tenant contract they can never satisfy.

The module is ATOMIC and says so by saying nothing — `supported_plane_sets` is
omitted rather than written as an explicit `()`. That keeps the kernel floor at
`0.1.0a56`, the earliest published kernel with `platform_tables`; writing the
keyword would raise the floor to `a61` where that constructor field first
appears, for a value the default already supplies.

**Kernel floor raised to `>=0.1.0a56`**, which is the honest minimum for a
module that declares `platform_tables` at all.

## 0.1.0a3 — 2026-08-13

Adds `AttestationKind.PRODUCT_MANIFEST`, the explicit claim that an exact
product release declares the product code and capability vocabulary in a
canonical `dotmac_kernel.ProductManifestSnapshot` document.

This is not provenance: provenance explains how bytes were built, while the
product manifest explains what product/capabilities those bytes declare. The
database already stores attestation kinds as unconstrained text, so this is a
closed Python vocabulary release with no migration or kernel-floor change.

## 0.1.0a2 — 2026-08-13

Adds the public `versions_dir()` locator required by a separately installed
consumer to compose the Release Catalog Alembic lineage without guessing the
package's internal path. No schema, model, or kernel-floor change.

## 0.1.0a1 — 2026-08-12

First release. Immutable, digest-addressed published artifacts and the
attestations that vouch for them.

**Identity.** `Digest` accepts only `sha256` at exactly 64 lowercase hex
characters, refusing rather than normalising — two spellings of one digest must
not both be storable against a UNIQUE column. `pinned_reference` refuses any
reference a publisher could move, and with `expected=` proves the reference and
the digest address the same bytes. Both raise under `ArtifactIdentityError`.

**Immutability, in three layers.** `publish_artifact` validates; `platform_api`
holds SELECT and INSERT only, so no request-path role can rewrite a published
artifact; `ck_release_artifacts_ref_pins_digest` closes the raw-SQL path.
`app_admin` retains UPDATE/DELETE as the offline repair role.

**Tables.** `release_artifacts` and `artifact_attestations` in `mod_rel`,
lineage root `rl_0001_release_artifacts`. Platform catalog tables: no
`tenant_id`, no RLS, `app_user` REVOKEd.

**Vocabularies.** `ArtifactKind` and `AttestationKind` are closed in Python and
stored as plain text with no CHECK — growth should cost a module release, not a
migration on every deployment.

**Deliberately absent:** channels, pins, artifact selection, the bytes, and any
`is_current` flag. Channels and pins wait for update authority, because a pin is
desired state only under vendor-automatic authority and is otherwise an offer.

Requires `dotmac-kernel >= 0.1.0a44`, the release that allocates `mod_rel`.
