# Changelog — dotmac-document-rendering

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## Asked without the table (unreleased, not tested)

- `documents_issued_for`: the documents of one record; people no longer reads the register table.

## More names at the front door (unreleased, not tested)

- The kinds of record that may see their documents are given by `dotmac_document_rendering` itself.

## Private records on other roads (unreleased, not tested)

The register says which record each issued file is about (`keeps_files`).

## 0.1.0a2 — UNRELEASED

- An issued document keeps which layout it was drawn with (`layout_ref`) and
  what drew it (`dr_0004`; not tested).
- Composing the module registers its settings; `register_pdf_settings` is gone,
  so an app has no call to forget.
- PDF renders run in a child process with a hard time limit and, on Linux, a
  memory limit and no network. Asset types come from content; SVG is refused;
  images are limited in pixels; failed loads count; `FileAssets.read` states
  organisation, module and purpose; more non-public addresses are refused.
- Renders see only the shipped DejaVu Sans and the template's own fonts;
  `local()` is refused.
- Adds the add-only issued-document register (`dr_0001`, `mod_docrender`), issue
  and identical reprint, and `optional:` assets. The module is now stateful; the
  kernel floor is `0.1.0a113`.
- Adds the general PDF maker (`make_pdf`, `WeasyPrintEngine`, the `pdf` extra),
  the safe-address asset rule, settings for allowed addresses and limits with a
  settings page, and the permissions `document_rendering.settings.read` and
  `.manage`.
- Adds an independent V2 frozen Billing-shaped contract and complete semantic
  projection while preserving the V1 public contract and golden.
- Retains actual persisted fact identity, recording time, producer digest,
  structured parties, all identifiers and ordered exact line provenance.
- Adds explicit missing-due-date/series-version handling and inert qualified
  HTTPS payment presentation without live lookup or URL fabrication.
- Uses Kernel103 shared cv1 domains for V2 semantic digests; bytes keep SHA-256.
- Isolates Decimal encoding/display from ambient precision, rounding and traps,
  retaining exact admitted digits and caller context. Oversized coefficients,
  exponents and scaled Money integers receive typed permanent refusals.
- Adds bounded strict in-memory PDF parsing and ordered text correspondence,
  rejecting encrypted, incomplete and active/external output. PDF annotations
  remain outside the bounded profile; production engine qualification is pending.
- Adds an independent V3 surface (additive; V1 and V2 contracts, wire form,
  digests and output are unchanged): `InvoiceDocumentFactV3` freezes the brand
  logo as `EmbeddedLogoAssetV3` (file id, png/jpeg media type, sha256, length
  up to 256 KiB). The request carries the logo bytes; the renderer checks
  magic bytes, length and digest, and emits only a `data:` `<img>`. A frozen
  payment link is visible text in V3, never an anchor.
- Adds `html_data_only_violations_v3` (no non-`data:` URL, active element,
  event handler or CSS `url(` anywhere in the HTML), `PdfEngineV3` declaring the
  `data-only` resource policy, and a reusable refusal conformance kit
  (`renderer_refusal_violations_v3`, `engine_refusal_violations_v3`) with an
  injected fetch spy: zero `file://`/`http://` fetches, hostile names inert,
  oversize/wrong-type/digest-mismatched logos refused, deterministic bytes.
- Logo dimensions are parsed from the PNG IHDR / JPEG SOFn header and refused
  above 4096x4096, at zero, or when the header is malformed.
- Rendering still imports no brand, files or storage owner; brand reaches it as
  frozen snapshots only.
- Adds `AccountStatementFactV1` (period, opening/closing balances, ordered
  entries with supplied running balances, parties, optional payment
  instructions, the same frozen `EmbeddedLogoAssetV3`), its lossless projection
  (`project_statement_v1`), exact `StatementTemplateCatalogV1` selection and a
  data-only HTML serializer. Every amount is formatted as supplied; nothing is
  summed or reconciled here. Statement PDF/service orchestration is not part of
  this change.
- Source candidate only: release, install-back, Sub qualification and product
  reconciler adoption remain separate work.

## 0.1.0a1 — published

- Adds immutable `InvoiceDocumentFactV1`, template, projection, request, result,
  renderer, PDF-engine, and typed error contracts.
- Adds deterministic template selection and semantic projection with exact
  decimal-string money, explicit currency/minor units, timezone-bound dates,
  ordered rows, omission decisions, and source-field correspondence.
- Adds a self-contained HTML renderer and a persistence-free PDF engine adapter.
- Adds reusable renderer conformance checks covering repeated projection,
  projection integrity, complete-byte integrity, provenance, and HTML semantic
  correspondence.
- Records the completed Sub and ERP product-first audit. Published and
  install-verified; publication did not establish product adoption.
