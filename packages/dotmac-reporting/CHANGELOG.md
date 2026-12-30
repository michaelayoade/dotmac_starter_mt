# Changelog - dotmac-reporting

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: close_period, retire,
  run_send_due. In a company ahead of world time, between midnight and one
  o'clock: a date of today is taken where it was refused as later than today
  (wider), and what ended yesterday counts as ended (narrower). Stored moments
  and days already stored stay as they are.

## Actions that always ended in an error (unreleased, not tested)

- D-1833: a report with dates shows again.
- D-1832: an export says in which audience it was asked.

## A duty's file says whether it may hold money (unreleased, not tested)

- D-1717.

## Unreleased

- A kept copy of a report of the books says it changed once something is posted into it (D-643; not tested).

## Unreleased, reports are sent by a person

- An older layout editor no longer overwrites a newer draft; it is told (D-873, not tested).
- A duty's file is not made of data whose records each carry their own right (D-998; not tested).
- A duty's file says which rights the data in it asks (D-949; not tested).
- A report on screen is downloaded (the figures as shown) or e-mailed by a
  person, the same for every report and saved view: a colleague gets a link that
  asks for sign-in; anybody else gets the file, which takes the data's export
  right and is sent after it was shown. Who, when and to whom is recorded; no
  address list is kept. An app registers `emailing.export_attachment` for
  `emailing.ATTACHMENT_KIND`.
- **Removed:** the scheduled file (`schedules`, `scheduled_exports`, migrations
  `rp_0011` and `rp_0014`, both in no release; "send on a day" on a layout;
  `ExportPorts.destinations` and `tell`; `reporting_part(schedules=)`). The
  reminder that a saved report is due stays. The two entries below about
  scheduled files are superseded.

## Unreleased, a scheduled file by link

- No file goes by mail: whoever switched a schedule on gets a link that asks
  them to sign in. The export right is asked at every run. A lost right or a
  person gone tells them (or their manager) and the export administrators,
  without anything from the file; no address to send to is a failed run.

## Unreleased, one road to a report

- Removed: report definitions with profiles and runs, period claims,
  classification and filing (`service`, `engine`, `claims`, `filing`,
  `ReportPorts`), which no page reached. Migration `rp_0016` refuses while any of
  it is kept. A scheduled file is now mailed to whoever switched it on.

## Unreleased, report builder

- A saved report may name its columns, is shared with roles, sits on a named
  dashboard (`/reports/dashboards`) and, with notices composed
  (`sending.module_that_sends`), reminds people on a day to read it. The message
  carries no figure. Migration `rp_0012_view_sharing`.

## 0.1.0a1 (unreleased)

- Scheduled exports: the app declares a job whose handler calls
  `schedules.run_scheduled_export`; a holder of `reporting.exports.administer`
  and of every right the file needs records data, layout version and
  destination (`switch_on`). Each run sends exactly that, in the job's name;
  a new version or destination needs a new `switch_on`. `ExportPorts` gains
  `destinations`; new event `reporting.scheduled_export_ready.v1`; migration
  `rp_0011`.

- `runner_rights.reporting_part`, `access.signed_in_viewer` (who a person is
  now, for work done in the background) and a start check that the export
  snapshot signs in as the runner's declared login.

One road for export files: the kernel's `export_dataset`. Breaking:

- A dataset is exported only if it declares `export_permission`, a `key` and an
  order ending with it; the person needs read AND export right at the request,
  at the run and at the download.
- `ExportPorts` needs `events` (ids only: `reporting.export_ready.v1` /
  `reporting.export_failed.v1` for queued exports), and a data object's file
  needs the display settings.
- The setting `export.max_rows` is gone: the kernel's `export.row_limit` holds.
- `dotmac_reporting.tabular` is gone: use `dotmac_kernel.tabular`.
- A published layout's version and further `parts` can be asked for. A run that
  is killed marks its record failed (`export_failed`). Migration `rp_0010`.

A line above the table may name the organisation, the month or the period, from
a fixed list; a date can be written as month and year (`012026`); stored export
files may be 64 MiB.

The export list tells a filter only to who holds its right, the export
administrator included.

File layouts are made on a page (`reporting.layouts.manage`, admins by default):
draft, preview from made-up examples, publish, history, and making a file through
`export_dataset`. A published version cannot be changed or truncated (`rp_0009`).
The name belongs to the version and is one per organisation. A file is made only
with the content that was shown, and every refusal leaves an audit line. A file
kind's layout has no free line that reads as data; its fixed text splits no line.
A brace that names no field is refused, and a refusal is marked at its entry. The
page shows one short row per column, the other options closed, and only what fits
the file type and field; what does not fit is not stored. Reports and
exports count a period in days of the app's time zone.

A file is counted and read in one snapshot: `ExportPorts` requires `snapshot`, a
tenant session in a REPEATABLE READ, read-only transaction. It is ready only with
every counted row and every chosen record; otherwise a queued export is failed,
with the reason (`rp_0008`), and a direct one is refused.

The export and report settings have a settings page ("Reports and exports"),
so an app composing this module starts.

First commit: public names and typed contracts, including the source port.

Then: `rp_0001` (reports, recipients, profiles, mappings, runs, stored rows) and
`rp_0002` (classification, reviews, row classes, filing settings, corrections,
filings, sections, acknowledgements). Forced row security everywhere. Published
profile content, the rows of a run that left draft, a signed filing, sections and
acknowledgements are protected by trigger; reviews are append-only. Events:
profile published, run blocked, run finalized, run delivered, run signed off, run
submitted.

Retention: `purge_due` scrubs personal values of periods older than `keep_months`
and discards the kept file (`FilesPort.discard`); counts, codes and the file's
digest stay. The profile no longer stores a list of source workbooks.

One claim per report and period (`rp_0003`, `dotmac_reporting.claims`): a period is
delivered by one party at a time. A claim is taken and committed before a file
leaves, moves to sending and then sent (with the file's digest) or released, and
keeps an append-only history that goes with its tenant. A claim left only claimed
can be continued by the same party after a set time; one left sending waits for a
person, who marks it sent or released with a name and a fixed reason code. A person
can pick up a released period for one party. Periods delivered before a switch are
recorded as sent with `import_sent`. The module's own delivery takes the claim too.

Text that a spreadsheet would read as a formula is written to the file with a
leading apostrophe, in every text cell and header, by the Kernel's `safe_cell`, the
one rule; a plain signed number and a lone `-` stay as they are. The stored value is not
changed. A profile cannot switch this off (`allow_formula` is refused), and such text
no longer blocks a row.

General export: declared datasets, CSV and Excel with formula text neutralised,
stored through `dotmac-files`, audited, expiring; large ones are handed over to
the application. Additive migrations `rp_0004_exports` and
`rp_0005_export_audit`; the module now needs `tenant_settings.v1` and
`tenant_audit_log.v1`, so the kernel floor is `0.1.0a113`.

The writers take several named sheets (`Sheet`, `csv_bytes`, `xlsx_bytes`) with
widths, number and date formats, header style, frozen header and autofilter. Text
follows the Kernel's `safe_cell`; a number with more than 15 significant digits
stays text; date values in a `datetime` column are Excel date cells (a moment with
a time zone stays text). Importing the writers no longer loads `dotmac-files`. A sheet can also
hold formulas (the `Formula` type, from code only; a row value of it is refused),
input checks and choice lists, range names, row styles and be hidden; an empty
cell is now truly blank.

Datasets and report definitions are manifest contributions. Large exports are a
queued task; the module now depends on `dotmac-durable-timers`. Added general
reports with grouping and totals, saved views and frozen figures of closed
periods (`rp_0006_general_reports`).

Then: report screens (`staff` surface) with filters, period, grouping, totals, saved
views, export with its state, period closing and past exports; permission
`reporting.reports.read`; exports can be cut to a period; a saved view goes when
its owner's account is removed unless shared (job `view_cleanup`); the `Dataset`
declaration moved to `dotmac_kernel.datasets`.

Then: a removed or deactivated account is refused at once by every saved view and
export call; exports of chosen records (`rp_0007`); columns from related records
(`dotmac_kernel.datasets.RelatedColumns`); columns and filters may name a permission.
