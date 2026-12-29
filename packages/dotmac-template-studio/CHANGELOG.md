# Changelog — dotmac-template-studio

## Send again with the kind's module off (unreleased, not tested)

- D-1861: it ended in an error. Narrowing: a kind nobody knows goes only to an
  address a private word may go to. Widening: none.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: the blocked addresses a person may see are asked of the company's day
  (the session is handed to the partner).

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _heading. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.

## Asked without the table (unreleased, not tested)

- `notice_told` and `ToldNotice`: who a dispatch told; ticketing no longer reads the message table.

## Two more names at the front door (unreleased, not tested)

- `render_starting_text`, `RenderedTemplate`.

## More names at the front door (unreleased, not tested)

- Publishing, rendering and address functions other modules use are given by `dotmac_template_studio` itself.

## Blocked addresses by who may see the person (unreleased, not tested)

- NARROWING (D-1796): without `party.see_all` the list of blocked addresses, its
  file and "Write to it again" cover only customers (account not closed) and
  their active contacts. Staff, suppliers, leads, sign-ups, unknown addresses,
  former customers and ended contacts are no longer shown or lifted by them.
  Where Party is not composed the list is empty.
- New single point `template_studio.blocked_scope`; Party gives it.

## Rights a page looks up (unreleased, not tested)

- D-1457: the message list looks up the rights of private records.

All notable changes to the `dotmac-template-studio` distribution. This package
follows [Semantic Versioning](https://semver.org). Pre-1.0 (`0.x`, incl. this
alpha) the surface is still settling — a `0.MINOR` bump may carry breaking
changes, each called out here.

## Our own fault isn't "nobody reached" (unreleased, not tested)

- `message_unreached_since`: without a dispatch only no address, opted out or
  nobody named count (S3).

## Nobody could be reached (unreleased, not tested)

Answers the kernel's `notice_unreached_since`. A message type switched off or
without a channel is the company's choice and doesn't count.

## Text that is read (unreleased, not tested)

- A template can be written for "Document", as the terms of an order are (D-1449).

## Blocked addresses (unreleased, not tested)

One list of the addresses nothing is sent to after a bounce or a block set by
hand: who, why, since when; "Write to it again" asks a reason and is written
down. A complaint, an erasure and an unsubscribe are not lifted there.
Advertising stays blocked.

## A bounce is heard (unreleased, not tested)

- `message_state` answers `bounced` (D-1473); a complaint counts as delivered.

## A customer's own messages and choices (unreleased, not tested)

Where the app composes dotmac-portal, a customer has "My messages" and "My
notices": pages the portal draws (`portal.own_page`). The app composes nothing
more; `manifest.with_portal` is gone. Only what was said to them as
a customer, and only kinds that may be switched off (D-1391, D-1416).

## Messages something waits for (unreleased, not tested)

- A message that warns of a stop (`warns_of_stop`) can't be switched off
  by the person (D-1417; not tested).

## Private records on other roads (unreleased, not tested)

The messages list leaves out messages about a private record the reader may not
know. `NoticeType.about`.
## Unreleased: the sign-in address of somebody switched off

- Written to only where they confirmed it themselves (not tested).

## Unreleased

- The same stopped notice on two records no longer blocks putting them together. (not tested)
- `standing` counts only queued and sent messages (D-596; not tested).
- `standing`: whether a message of a key still stands (not tested).

- `message_reason`: why an occurrence reached nobody (not tested).
- A module offering groups may list them to be picked (not tested).

- Without a stored display setting, rendered documents write dates as Starter's declared default, now `02 Jan 2027`.

### Notices

- Modules declare `NoticeType` entries (`template_studio.notices`) and may add
  `NoticeChannel`s (`template_studio.channels`; email is built in), then call
  `raise_notice`. One occurrence key queues at most one message per person and
  channel.
- Administrators set channels, templates, recipients, quiet hours and opt-out per
  type; people set preferences. New permissions
  `template_studio.notices.manage` and `.preferences`.
- Messages are kernel dispatches; delivery, receipts and attachment bytes are the
  kernel relay's. `ts_0006` adds three tables and verifies `outbox_relay.v1`.

### Typed variables and settings brand

- `RenderContext(types=...)`: `integer`, `decimal`, `date`, `datetime` values are
  written with the organisation's `display` settings; a wrong type is refused.
  New setting `template_studio.group_thousands` (default on).
- Declares `tenant_settings.v1` (verified by `ts_0005`); kernel floor a113. An
  assembly must bind the prerequisite before upgrading.
- `settings_brand()`: a brand source over the tenant's brand settings.
- Every screen draws with `dotmac-ui`'s shared components; no inline styles and
  no explanatory text. The assembly must compose `dotmac_ui.template_dir()`.

### Optional email layout and brand resolver (S4; TS-5)

Still source-only at the `0.2.0a6+dev` marker.

- A layout is an ordinary template on channel `email_layout` with the reserved
  `email_layout` context (no new table): versioned, published, restored, audited
  and edited through the existing editor. Its html and text parts need exactly
  one top-level `{content}` slot (not in a section, not in an attribute) and go
  through the same sanitizer and scanner rules as any part.
- `configure_brand(BrandSpec(variables, resolver, url=, optional=))`: the product
  registers brand variable names and a `resolver(db, tenant_id) -> {name: str}`
  at assembly time. `url` names are scheme-checked; undeclared or missing
  non-optional values refuse. With no spec the layout vocabulary is `{content}`
  only, so a layout using any brand variable fails validation (fail closed).
- Migration `ts_0005_layout_slug`: nullable `template_versions.layout_slug` (a
  revision opts in to a layout; default none, no backfill, down drops it).
- Assembly: the message is rendered and validated first; the layout is rendered
  with a random per-render token for the slot and the finished content is spliced
  in. Html content must be a strictly nested fragment (no wrapper, comment or
  unbalanced tag). A missing, inactive or unpublished layout, or a failing
  resolver, refuses the render (never an unwrapped send). Revisions without a
  layout render byte-identically.
- Publishing a revision or layout dry-runs the assembly (a layout publish also
  re-checks every published message using it). `deploycheck` validates layouts
  and each opt-in against the current brand spec and resolver.
- API: `VersionCreate`/`VersionUpdate`/`VersionRead.layout_slug`;
  `service.list_layouts`, `service.layout_problems`.

### Editor, deploy check and optional maker-checker (S3; ADR-0006 § 5h)

Still source-only at the `0.2.0a6+dev` marker.

- Staff editor: a version workspace at `/templates/{id}/versions/{n}` to edit a
  draft (subject, text, optional html) through the same validation and sanitizer
  as the API (refusals are shown), preview with the context's `sample` values
  (text escaped; html ONLY inside `<iframe sandbox>` with no `allow-scripts` and
  no `allow-same-origin`, plus a `default-src 'none'` CSP in the `srcdoc`), a
  per-part plain-text diff against the published revision, deactivate and
  reactivate, and an explicit confirmation page before publish or restore.
  Preview needs `templates.manage`; confirmation needs `templates.publish`. The
  edit, status, test-send, restore and publish forms all carry the CSRF token.
- Service: `render_preview` (any revision, sample values), `diff_against_published`,
  `restore_version` (audited as `template_studio.version.restore`),
  `list_published_revisions`. `update_version` treats an explicit empty subject
  as "clear it".
- "Send test to me": `configure_test_send(callable, channels=("email",))` is the
  product's delivery seam (`OwnAddressTestMessage`, `OwnAddressSender`). The
  message is addressed to the acting user's own account address; there is no
  recipient input. Hidden until a sender is configured; each attempt is audited
  (`template_studio.version.test_send`) and limited to 5 per 10 minutes per user
  per process.
- Optional maker-checker: setting `template_studio/require_separate_publisher`
  (tenant, default OFF, never compulsory). When on, the author cannot be the
  first publisher of a revision (`PublishRefusedError`, audited as
  `template_studio.version.publish_refused`, HTTP 409 on the API). Restoring an
  already-published revision is unaffected. The module now declares the
  `template_studio` setting domain and three audit actions.
- Deploy check: `python -m dotmac_template_studio.deploycheck --import <app>`
  (or `deploycheck.check_published_revisions`) runs `validate_revision` over every
  published revision of every tenant, enumerating tenants through the runtime's
  resolver session and reading each inside its own `tenant_session`. Reports
  slug, channel, revision and problems, never content; exits 1 on any failure.
  Run it before bumping this package's pin.
- A subject now refuses control characters (Cc), line breaks, bidi controls and
  every format character (Cf) EXCEPT an explicit allowlist (`SUBJECT_ALLOWED_FORMAT`:
  U+00AD, U+200C, U+200D, U+200E, U+200F, U+061C), at save and at render. This
  admits ZWNJ, ZWJ and the soft hyphen in names while Unicode tag characters,
  invisible operators and the width-less spaces stay refused.
- `publish_version` and `restore_version` re-run `validate_revision` against the
  CURRENT context and refuse a revision that no longer validates. While the
  maker-checker setting is on, a revision with no recorded author cannot be
  published; the rule compares the original author only (editing someone else's
  draft does not change it).
- Deploy check: a tenant that cannot be checked is reported (exception type only)
  and the run continues; exit 2 if any tenant errored, 1 if any revision failed.

Source change only: the declared version stays at the `0.2.0a6+dev` development marker (not a release) (ADR-0006 § 5h, § 5i).

- `RenderContext` gains additive v2 declarations: `required`, `optional`, `url`,
  `lists` (name to item variables), `sample` and `max_list_items`. A context that
  declares only `variables` is unchanged.
- New `rendering.render_part` renders one part: `text` raw, `html` escaped with
  `url` values scheme-checked (http, https, mailto) and attribute-escaped,
  `subject` refusing CR/LF. Adds logic-less sections `{#name}…{/name}` and
  `{^name}…{/name}` (depth at most 2, bounded list length and output). The
  existing `render()` and flat placeholder pattern are untouched.
- New `validation.validate_revision` / `check_revision`. `create_version` and
  `update_version` now refuse unknown variables, missing `required` variables,
  mis-nested or unbalanced sections, undeclared section names and item variables
  used outside their list. A saved `{#x}` in a legacy context that declares no
  lists is now refused (it previously saved and rendered literally).
- `render_published` renders through `render_part`; flat templates are
  byte-identical.
- Html part: a placeholder is allowed only in element text, or as the whole
  value of a quoted `href`/`src` when the variable is declared `url`; any other
  in-tag, comment or script/style position is refused at save and at render.
  `url` values also refuse control and invisible format characters.
- A list's item variables are never filled from outer values; a context may not
  declare one name as both a scalar and an item variable.
- A subject refuses every line break and control character (NUL, tab, C0, DEL,
  NEL, U+2028/2029), in its source at save and in its rendered result. Each part
  is bounded to 1,000,000 characters at save.

- **Optional html part (TS-3, ADR-0006 § 5h).** Migration `ts_0004_html_body`
  adds a nullable `template_versions.html_body`; `body` stays the text part, an
  existing row keeps `NULL` (no html part, no backfill), and the table's FORCEd
  RLS policy and grants cover the new column unchanged. The downgrade drops it.
  `VersionCreate`/`VersionUpdate`/`VersionRead` gain an optional `html_body`
  (omitted on PATCH keeps it, explicit `null` removes it); `RenderResult` gains
  an optional `html`. `TemplateSeed` gains `html_body`; seeding still skips an
  existing template whole, so it never adds html to or edits an operator's row.
  Clients that send no html behave exactly as before.
- **Save-time html pipeline.** The S1 placeholder rules run first, then the html
  must survive an `nh3` allowlist sanitizer UNCHANGED (`htmlsanitize`): a part the
  sanitizer would alter is REFUSED with the list of what would be removed, never
  silently stripped; the sanitized html is what is stored. The allowlist (tags,
  per-tag attributes, inline-style properties, `http`/`https`/`mailto` URL
  schemes, no `position`, `url(`, `expression`, `behavior`) is documented in the
  module and frozen by a test. Rendered output is not re-sanitized at send time
  (see the module docstring). `service.render_published_parts` returns subject,
  text and html; `render_published` is unchanged and renders no html.
- `compose_email`: `RenderedEmailPart` and `ComposedEmail` gain an optional
  `html`. When parts carry html it is composed separately in the same order; mixed
  parts (some with html, some without) and a doctype outside the first part are
  refused. Text-only composition is byte-identical.
- html doctype: the exact XHTML 1.0 Transitional doctype string is accepted in
  addition to `<!doctype html>`; any other declaration is still refused.
- Html hardening (review): a character reference that decodes to `{` or `}`
  (`&#123;`, `&lbrace;`, ...) is refused, and the stored html is validated again
  against every revision rule before saving; with a context, the renderer reads
  only the context's declared scalars from `values`; an `<img src>` placeholder
  renders http(s) only; bidirectional controls are refused in html source and
  substituted values; a blank html part is refused; save-time sanitizing is
  linear in the part's size, skipped for an oversized part, and `html_body` is
  bounded by the schema to the template size cap.
- New dependency `nh3` (`>=0.3.7,<0.4`, MIT, abi3 wheels).
- **Upgrade note.** The html part is a body fragment: `<html>`, `<head>`, `<body>`,
  `class`/`id` attributes, `<style>`, comments and conditional comments are
  refused. A text-only integration needs no change.

### Render-time behaviour change (upgrade note)

Rows already published before this change are not re-validated on upgrade, but
`render_published` now parses every body and subject at send time. A published
row containing a section-like token (`{#a}`, `{^a}`, `{/x}`) that does not form
a valid declared section, or a subject containing a line break or control
character, now raises `BadRequestError` when rendered instead of sending the
text literally. A consumer MUST run `validation.validate_revision` over every
one of its published revisions (the TS-6 sweep) and repair or republish any that
report problems BEFORE bumping its pin to a release containing this change.

## 0.2.0a5 — 2026-09-30

- Add `service.compose_email` for lossless, ordered composition of already
  rendered email parts, with an explicit primary subject and immutable source
  parts. Event grouping, recipient policy and delivery remain with their owners.
- Expose single-brace substitution from `dotmac_template_studio.rendering`
  without assembling routes, database models or Kernel web dependencies.
  `service.render` retains its existing error contract for authoring callers.

## 0.2.0a4 — 2026-08-25

Adopts module contract generation 2 for the staff browser surface.

### Changed

- Declares a `staff_admin` `WebSurfaceContribution` with named routes,
  namespaced templates, UI-contract compatibility, htmx capability requirement
  and route-derived navigation.
- Routes are facet-prefix-relative and use the shared cookie permission guard;
  templates resolve sibling URLs by route name instead of hardcoding `/admin`.
- Templates receive the existing typed `TemplateRead` / `VersionRead`
  projections rather than live SQLAlchemy rows.
- Native forms carry the same signed CSRF proof as the htmx header transport.
- Kernel floor raised to `>=0.1.0a97`, which introduced this contract.

## 0.2.0a3 — 2026-08-13

Declares the database EFFECTS this lineage needs instead of naming a foreign
revision (ADR-0006 D1 amendment).

### Changed

- `ts_0001_templates` previously read
  `depends_on = ("0001_initial_tenant_schema",)`. That edge is true only in an
  assembly that runs the kernel lineage: ERP hosts `public.tenants` in its own
  lineage and can never run kernel `0001`, so the module was un-installable
  there for want of a foreign-key target. The manifest now declares
  `requires=("tenant_scope_catalog.v1", "module_database_roles.v1")`, the root
  resolves its `depends_on` from the assembly's bindings, and `upgrade()` proves
  both effects against the live catalog before any DDL.
- Kernel floor raised to `>=0.1.0a56`, the release that added the prerequisite
  contract. A kernel below it cannot import this manifest.


## Unreleased

## 0.2.0a2 — 2026-08-10

Seeding — the gap the source audit found and named Sub's implementation as the
source for. Additive; no migration.

### Added
- **`TemplateSeed` / `seed_templates()` / `SeedOutcome`.** Create a tenant's
  default templates, idempotently, on every deploy. Three rules, each carried
  across from Sub:
  1. **Upsert by identity** (`slug`, `channel`), never by content — matching on
     body would re-create a template every time an operator edited it.
  2. **Never clobber an edit.** An existing template is left completely alone:
     no new version, no republish, no metadata touch. `SeedOutcome` reports what
     it `skipped` rather than returning a bare count, so "why is my wording
     back?" has the answer "it never was".
  3. **Derive from the declaration**, so a default's wording has one home.
- Seeded templates are **published**, not left as drafts — a draft is invisible
  to `render_published`, so a seeded draft would make the deployment look broken.
- Seeds are validated against their render context at seed time, so a broken
  default fails the DEPLOY rather than the send.

## 0.2.0a1 — 2026-08-10

Re-based on the notification contract selected by the Template Studio source
audit (ADR-0006 § 5b; evidence in
`docs/inventories/template-studio-source-audit.md`). **Breaking across the whole
surface** — a `0.MINOR` bump, as this changelog's header warns pre-1.0.

### Changed — BREAKING
- **Placeholder syntax is single-brace `{variable}`.** The previous
  `{{variable}}` is now REJECTED at save time. This is not a style change: it is
  Sub's production contract, ported with its behaviour tests, and double braces
  are the syntax that leaked a literal `{{amount}}` to customers because the live
  renderer filled single braces only. Every existing body must be rewritten.
- **`kind` is gone, and `kind=document` with it.** ERP's document templates need
  Jinja control flow, filters and page geometry; this module substitutes rather
  than evaluates, deliberately. Documents are a separate foundation owner.
- **Identity is `(tenant_id, slug, channel)`.** `channel` is now NOT NULL and
  part of the unique key rather than a nullable attribute, so one message can
  exist as `email` and `sms` with different wording — the shape Sub's seeded rows
  actually need, which the old `kind`-discriminated key could not represent.
- **The render route is `POST /template-studio/render/{slug}/{channel}`** (was
  `/render/{kind}/{slug}`), and `service.render_published` /
  `service.get_by_slug` take `(slug, channel)`.
- **`TemplateUpdate` no longer accepts `channel`.** Slug, channel and context are
  identity or contract, not editable metadata — changing them is a
  delete-and-recreate.
- **`list_templates` filters by `channel=`, not `kind=`.**

### Added
- **`RenderContext` and `register_contexts()`** — the product declares which send
  paths exist and exactly which variables each can supply; this module owns the
  checking and knows none of the names (ADR-0008: a vocabulary is a declaration
  registry, never an enum). A deployment that registers no context can create no
  template, which is the intended fail-closed behaviour.
- **Save-time placeholder validation.** `create_version` / `update_version` reject
  double braces and any variable the template's context cannot supply, before
  anything is stored. This is the load-bearing rule: a template that saves cannot
  later produce a half-substituted message, because every name it uses is known
  to exist before it can be published.
- **`ts_0002_notify_identity`** — drops `kind` and its CHECK, adds `context`,
  makes `channel` NOT NULL, and swaps the unique constraint. Existing rows are
  development data only; see the revision's docstring for the backfill note.
- The admin editor now lists the variables the template's context supplies, and
  shows a warning instead of a form when that context is not registered.

### Migration notes
No product consumer has cut over (`EXTRACTION.toml` still reads
`audit-required`), so there is no upgrade path to write beyond `ts_0002`. An
assembly upgrading must register at least one `RenderContext` before boot — see
`app/assembly.py` for the reference registration.

## 0.1.0a1 — 2026-08-06

First alpha, and the first INSTALLABLE STATEFUL MODULE in the fleet (ADR-0006 M1).

### Added
- **`mod_tstudio` namespace and the `ts` migration lineage.** Allocated in the
  kernel's `MIGRATION_OWNER_LEDGER` (kernel `0.1.0a13`) and declared by this
  module's manifest; `NamespaceRegistry` refuses the composition if the two ever
  disagree. Lineage root `ts_0001_templates` carries branch label
  `template_studio` and orders itself after the kernel's `tenants` table with
  `depends_on`, never `down_revision`.
- **Two tenant-scoped tables**, `templates` and `template_versions`, both with
  `tenant_id NOT NULL`, composite uniques including `tenant_id`, RLS ENABLEd and
  FORCEd, a tenant-isolation policy, and online-role grants — all in the one
  migration that creates them. `template_versions` references its parent through
  a COMPOSITE `(tenant_id, template_id)` foreign key, so a version row can never
  point at another tenant's template even with RLS bypassed.
- **`service`** — the module's one decision owner: version allocation,
  publication, published-revision immutability, variable extraction, and
  rendering. Placeholder substitution is a regex, deliberately not a Jinja
  environment: a tenant-authored body is untrusted input.
- **JSON API** under `/template-studio`, guarded by four declared permissions
  (`read`, `manage`, `publish`, `render` — publish is separate from manage
  because authoring a draft and changing what customers receive are different
  decisions). Six declared audit actions; rendering writes none, since one row
  per outbound message would flood a tenant's log with traffic rather than
  decisions.
- **Admin surface** at `/admin/templates`, mounted through the kernel's
  `packaged_template_dirs` slot. Screens style themselves with `--dmui-*` tokens
  rather than the host's utility classes — see the README for why that is
  structural rather than a preference.

### Requires
- `dotmac-kernel >= 0.1.0a13` — earlier kernels have neither the
  `packaged_template_dirs` composition slot nor the `mod_tstudio` ledger row, so
  they cannot register this module at all.
