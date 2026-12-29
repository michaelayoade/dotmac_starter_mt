# Changelog — dotmac-surveys

## Only public names of Forms (unreleased, not tested)

- The manifest and sv_0007 no longer reach inside it.

## Unreleased (28 December 2026)

- Removed: the rating setting record and its two rights are gone (left over). The
  rating settings and their page are unchanged. The table, its rows and its upgrade steps stay.

## Forms is used by its front door (unreleased, not tested)

- What this module takes from Forms comes from `dotmac_forms` itself.

## A renewed link says when it was given (unreleased, not tested)

- A survey link renewed during a pause isn't ended as an old one.

## 0.2.0a2 — unreleased

- An invitation no longer goes to an address open only for offers (not tested).
- The manifest declares `forms`, which the module imports as it loads (not tested).
- Published surveys are versions in the shared questionnaire; the upgrade carries existing ones over (sv_0007).

- Public page of the one-time link, mail on ticket closing with a period and the consent list, a new link on request.

- A survey link is stored sealed, never readable, and looked up by its digest
  (`sv_0004`; needs `app_key_guard.v1` and an app key; not tested).
- Kernel floor `>=0.1.0a113`: the models declare their audit columns (`dotmac_kernel.audit_columns`).
Loads and runs on kernel 0.1.0a107 with nothing newer.

### Review fixes (`sv_0002_ratings`, still unreleased)

- Ratings asked about a removed record are deleted with it (`sv_0003`; needs `record_removal.v1`).
- The downgrade refuses while any rating request, rating survey or saved rating
  setting exists, instead of deleting them.
- A request keeps the scale and positive line it was asked under; answers and
  figures use those, so later setting changes never move a past month. An
  import keeps the lines it brings, or the day's settings.
- A fractional rating (4.5) is refused. `by_ref` keeps who answered (neutral
  reference, `submitted_by`), also on import. A cycle is asked once whatever
  became of its request. Trend points and months with nothing asked are left
  out. The downgrade turns row security off first so a restricted owner gets an
  error, never a false "nothing held". An import looks up an already imported
  row before checking the scale, and checks positive_from against the final
  scale. A rating view gives the scale and line it was asked under.

### Ratings (`sv_0002_ratings`)

One rating store fed by any number of sources. A source is an opaque
`subject_type` string the owner of the subject chooses; the tenant lists the
enabled ones in its rating settings. Nothing about questions, scale, channels,
timing or source names is fixed in code.

- New table `rating_settings` (one row per tenant, versioned, forced row
  security, no delete right). Defaults when no row exists: off, scale 5,
  positive from 4, comments allowed, no expiry, no sources.
- Additive columns on released tables: `surveys.purpose` (server default
  `survey`), subject, cycle, names, `rated_kind`/`rated_id` (who or what was rated besides the subject), `asked_via` (a code, never interpreted), dates and `token_digest` on
  `survey_invitations`, and comment, kind and route on `survey_responses`.
  The old `token` column becomes empty-able; a rating link stores only the
  SHA-256 digest of its token. Invitation status gains `withdrawn`. One active
  rating survey per tenant; one request per (subject, cycle).
- Commands: `rating_settings`, `save_rating_settings`, `ensure_rating_survey`,
  `ask_rating`, `issue_rating_link`, `answer_rating`, `withdraw_rating`,
  `expire_due`, `import_rating` (original ids and dates kept).
- Reads: `rating_for`, `rating_rows`, `rating_summary`, `rating_by`,
  `rating_trend`; filters use the finishing date and the number asked is not
  narrowed by an answered-only list.
- `rating_by` and `rating_trend` take `tz` (an IANA zone, UTC if absent) for months and days; groups are team, rated, asked_via, source, month.
- The scale setting is capped at 2 to 5 by the released rating check.
- A rating never locks or recounts the survey row.
- No event is declared; no ports bundle is needed yet.

### Kernel import

- `conflict_savepoint` comes from `dotmac_kernel.transactions` (the engine-free
  public surface, a98), not the eager `dotmac_kernel.db`. Floor `>=0.1.0a98`.

## 0.2.0a1 — unreleased

- Batch structural answer validation in a private native extension, preserving error ordering, Unicode and public Python contracts.
- Batch rating and NPS cohort arithmetic with the shared private Decimal source
  core, preserving sequential rounding, context flags and first-failure order.
- Include pinned standalone native build inputs and upstream license in the source archive.


## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32480579585`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

### Added

- Product-first tenant Surveys owner sourced from Sub's typed survey lifecycle.
- Typed four-question contract, guarded lifecycle, opaque-source invitations,
  tracked and public responses, exact rating/NPS validation, and rebuildable
  aggregates.
- Independent `sv` migration lineage in `mod_surveys`, with tenant-composite
  foreign keys and ENABLEd plus FORCEd row-level security on all three tables.

### Changed from the source

- Ticket/work-order trigger enums, subscriber/person/product foreign keys,
  delivery state and direct transaction completion stay outside the module.
- Activated definitions are immutable; a changed questionnaire is a new Survey,
  preventing one aggregate from silently mixing response schemas.
