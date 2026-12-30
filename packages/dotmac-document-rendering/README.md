# dotmac-document-rendering

`dotmac-document-rendering` turns a complete immutable billing fact into a
canonical semantic document and then into complete HTML or PDF bytes. It is a
optional module. Its renderers keep no state; its one table is the issued-
document register below. Its invoice and statement renderers make no network
calls; only the general PDF maker below does, in one module.

The ownership boundary is deliberate:

- Billing owns invoice meaning, numbering, frozen facts, corrections, and the
  official-artifact relation.
- This package owns template selection, semantic projection, exact formatting,
  renderer provenance, and typed rendering outcomes.
- `dotmac-files` owns opaque bytes at rest.
- The consuming assembly owns bindings, orchestration, idempotency, retry, and
  reconciliation.

The published V1 input is `InvoiceDocumentFactV1`. Every value needed to reproduce an
issued document is carried by value; a renderer never looks an invoice,
customer, setting, brand asset, tax policy, FX observation, or payment account
up while rendering.

## General PDF maker

`make_pdf(html, policy=..., files=..., access=...)` turns complete HTML into
PDF bytes, the page count and a `sha256:` fingerprint, or raises `PdfRefused`
with a stable code and produces nothing. Install the `pdf` extra and the Pango
system libraries.

The HTML must come from the calling module's templates with escaped values.

A document may load two things: `data:` URIs and `stored-file:<uuid>` through
the `FileAssets` reader the caller composes over `dotmac-files`. Nothing is
fetched from an address: a picture is a file in the app. No local file is ever
opened. One refused asset refuses the document.

What an asset is comes from its bytes. PNG, JPEG, GIF, WebP, TrueType, OpenType,
WOFF and stylesheets are accepted; markup, and so SVG, is refused. Images are
limited in pixels before they are decoded.

Composing the module brings its settings and their page; the app has nothing to
register. It builds the policy with `pdf_policy(read)`, where `read(key)`
resolves this module's setting for the tenant. All settings have defaults.

### Required and optional assets

An asset is required unless the template writes `optional:` before its
reference, as in `<img src="optional:stored-file:...">`. A required asset that
cannot be loaded or used refuses the whole document with a reason. An optional
one is left out, listed in `MadePdf.omitted` and recorded on the issued row.

### Processes

The child ends itself by CPU limit and alarm if its parent dies. It writes only
into a folder made for that render and removed with it. At most
`max_concurrent_renders` run at once in one process; a further one is refused as
`busy`. On Linux it enters a Landlock domain, so it cannot read another
process's environment or memory; a kernel without Landlock renders nothing.

### Fonts

A render sees only the fonts shipped with this package (DejaVu Sans, regular and
bold; `fonts/LICENSE`) and those the template loads with `@font-face` from a
`data:` URI, a stored file or an allowed address. Other family names fall back to
DejaVu Sans. `local()` is refused, so no server's installed fonts reach a
document.

### The render process

Every render, small or large, runs in a child process of its own. It has an
almost empty environment, no database connection and no network: it asks this
process for each asset, so the address rule runs here. It is killed when it
passes `time_limit_seconds`, and the refusal is `resource_limit`.

On Linux its memory is limited (`memory_limit_mb`, the same refusal) and a
kernel filter refuses socket calls; where either cannot be set up, nothing is
rendered. **On macOS there is no memory limit** and only Python's own socket
calls are refused. The filter was tested on arm64 Linux; the x86-64 numbers were
not (emulated x86-64 refuses to render). The data-only refusal kit's fetch spy
sees this process only, not the child.

## Tests

The engine tests fail with "Pango missing" where the engine cannot load. On a Mac
without Pango, say so with `DOTMAC_MAC_WITHOUT_PANGO=1` to skip them.

## Issued documents

`issue_document` takes the caller's `IssueRequest`, a `render(number)` function,
the files port and, when the caller numbers this kind of document, a `number()`
function over `dotmac-numbering`. It records number, template version, file,
fingerprint, omitted assets, who and when in `mod_docrender.issued_documents`,
which the application login can only add to. The number is taken after the
document is rendered, so rendering does not hold the series and a failed render
leaves no gap; if another document takes it meanwhile, this one is rendered
again. A repeated `request_key` returns the same document. `reprint_document`
returns the stored bytes, proved by the fingerprint.

## What the files module must provide

`IssuedFiles` is `save`, `read_target` and `read_checked`, as `dotmac-files`'
`DeclaredFileStore` has them, and `place_hold`, as `dotmac_files.place_hold` has
it: the caller composes the two. The hold keeps an issued file from deletion
even when its record links are released. `FileAssets` is composed over
`file_read_targets` and `read_files`; see its docstring, and check a reader with
`file_assets_violations`. No function commits.

## Composition

An assembly constructs a `TemplateCatalog` from immutable
`DocumentTemplateV1` artifacts and explicit `DocumentProfileBinding` rows, then
calls `render_document` with a `DocumentRenderer`. The package includes a pure
`DeterministicHtmlRenderer`, a credential-free `InMemoryDocumentRenderer` fake,
and a `PdfDocumentRenderer` adapter around an explicitly installed local
`PdfEngine`.

Consumers should run `renderer_contract_violations` against every renderer
implementation. An empty result is the reusable conformance pass.

The package is currently audit-complete but unadopted. Supply does not move
authority; the first real product cutover remains a separate composition and
retirement change.

## Frozen Billing fact successor (source candidate)

`0.1.0a2` adds a separate V2 surface; V1 constructors, validation, canonical
wire form, hashes and output remain unchanged. V2 carries Billing's persisted
fact UUID, exact version and recording instant, with the original Billing
presentation-model digest retained separately from the renderer's semantic
projection digest and the `sha256:` bytes checksum. It uses the shared
`dotmac_kernel.semantic_encoding` cv1 domain encoding, requiring published
Kernel `>=0.1.0a103`.

An assembly maps the public `StoredInvoiceDocumentFactV1` query result by value
into V2. Preserve opaque profile versions, structured addresses, trading names,
all registered and tax identifiers, frozen timezone, ordered exact line amounts
and `price_source_version`. Recorded line provenance is the stored parent fact
and line number. Billing V1 freezes neither a numbering series version nor
price origin tags: leave the series version absent and do not invent catalog,
manual or rated provenance. A missing due date is an explicit omission; do not
invent payment terms. Verified due-date bases freeze payment-terms code and
version, which the map preserves; unknown/unverified bases may omit that
evidence. No financial amount is recomputed.

Bank fields and payment narrative come from the fact. Billing's current public
V1 has no payment URL. Linked V2 examples qualify a future source-owned frozen
HTTPS value; they do not establish a Billing V1 mapping. Never reinterpret
narrative as a link or look up live `brand.app_url`. Links are escaped inert
presentation values and the renderer performs no fetch.

This successor is unpublished source. Sub Kernel98 qualification, renderer
release and install-back proof, exact product pinning, artifact reconciliation,
parity and retirement of displaced writers remain future work. No Billing or
Numbering runtime, migration, product writer or official-artifact authority
changes here.

V2 PDF success requires a strict in-memory structural check and complete
ordered extracted text correspondence within the bounded PDF profile. It rejects
blank, incomplete, encrypted and active/external documents, and permits supported
compressed streams under decoded-content budgets. PDF annotations are refused;
a frozen payment URL is visible text only. This qualifies output from a trusted
composed engine; it does not prove visual fidelity, accessibility, a hard CPU
deadline or the absence of transient allocations. Actual PDF engine and product
qualification remain pending.

V2 hashes and financial text use an isolated Decimal context, preserving every
admitted digit independently of caller precision, rounding or traps. Coefficients,
absolute exponents and scaled Money integer digits are bounded at 4,096; values
beyond those bounds fail with a typed refusal. The document currency contract
and Kernel103 cv1 encoding stay unchanged, and caller contexts are preserved.

## Embedded logo and data-only output (V3, source candidate)

V3 is additive in the unreleased `0.1.0a2`; V1 and V2 are unchanged.
`InvoiceDocumentFactV3` replaces V2's bare brand file reference with an
`EmbeddedLogoAssetV3` snapshot frozen at issue: `{file_id, media_type
(image/png|image/jpeg), sha256, byte_length <= 256 KiB}`. The bytes travel in
`RenderRequestV3.logo_content`, read by the assembly through a scoped verified
read of `dotmac-files`; this package never reads a file, brand or URL. Before
use the bytes are checked for exact length, PNG/JPEG magic bytes and the frozen
sha256, and the width and height parsed from the PNG IHDR or JPEG SOFn header must each be 1 to 4096 pixels (no pixel is decoded); any mismatch is a permanent `fact_shape_invalid` refusal with no
payload. The only resource a V3 document references is the `data:` image the
renderer builds from those verified bytes, and `html_data_only_violations_v3`
fails the render if any other URL, active element or stylesheet reference
appears. A frozen payment link is shown as text, not as an anchor.

`PdfEngineV3` adds `resource_policy = "data-only"`: the engine fetches no
file, network or relative resource. `PdfDocumentRendererV3` refuses an engine
that does not declare it. Run `renderer_refusal_violations_v3` and
`engine_refusal_violations_v3` (with a process-level `FetchSpy` supplied by the
caller) against every renderer and engine; an empty result is the pass. A spy
sees only its own process, so a subprocess or remote engine needs an
observation point at its own boundary. Passing the kit is necessary, not
sufficient: a real engine must pass it inside its own sandbox, and its
declared policy proves nothing by itself.

## Account statements (source candidate)

`AccountStatementFactV1` is a second by-value input: a customer account over a
period, with the opening balance, ordered entries (each carrying its supplied
debit, credit and running balance), totals and closing balance. The package
formats those values and derives none of them; reconciling entries to the
closing balance belongs to the fact's owner. `StatementTemplateCatalogV1`
selects a template by exact `(statement_profile_code, statement_profile_version,
media_type)` binding and requires the statement label set
(`DEFAULT_ENGLISH_LABELS_STATEMENT_V1`). `project_statement_v1` produces the
semantic projection and `statement_html_v1` serializes it under the same
data-only policy and embedded logo rules as V3 invoices. There is no statement
PDF or orchestration service yet.

## Running the renderer on `dotmac_kernel.child_process`

What the renderer passes to `ChildProcess`:

| Pass | Value |
|---|---|
| `target` | `"dotmac_document_rendering.render_child:<function taking a Channel>"` |
| `env` | only what it needs: `HOME` set to the folder made for this render, `LANG`, and the font and library path variables it inherits today |
| `memory_limit_bytes` | from `memory_limit_mb` (a Linux kernel limit) |
| `receive(timeout=...)` | the time left of `time_limit_seconds`; on `ChildTimeout`, `kill()` |
| `receive(max_body=...)` | the largest answer it accepts (the output limit, or an asset address) |
| `keep_output` | leave off: the engine logs addresses, passwords included |

Call `kill()` in a `finally` block. The folder, the CPU limit, Landlock, the
socket filter, the asset rule and `max_concurrent_renders` stay in this package.

## Release checklist

- Run the engine tests on a real x86-64 Linux machine in CI. Emulation refuses
  to render, so the x86-64 socket filter has not been run.
