# dotmac-reporting

One report module for any app: ready-made and saved reports over the data other
modules declare, exports and their file layouts, files a person downloads or
e-mails, and the stored figures of closed periods.

The module owns no facts and imports no other business module. A regulator, a
country or an app is data in a layout, never a name in code.

Services flush inside the caller's transaction; they never commit, roll back or
open a connection.

## Writing CSV and Excel

`dotmac_kernel.tabular` is the one writer. Describe each table as a `Sheet`
(typed `SourceColumn`s and rows in column order, plus optional name, widths or
`fit_widths`, number formats, header and cell styles, frozen header, autofilter,
`Formula` columns, `Check` lists, range names and hidden sheets) and
call `csv_bytes(sheet, row_limit=…)` or `xlsx_bytes(sheets, row_limit=…)`. Above
the limit the file is refused. One thing CSV cannot do: a plain signed
number in a text column, such as a phone number starting with `+`, keeps its
characters but Excel may show it as a number. An Excel file stores it as text.
 Text follows the Kernel's `safe_cell`; a number
Excel would round is written as text. Writing bytes needs no files module at run
time; the distribution still declares it for the stored exports below.

A value that is not text, a whole number, `Decimal`, `bool`, `date`, `datetime`
or a string enum is refused. An app converts first:

- a `float`: `Decimal(str(value))`, quantized where it is money;
- a `time` or a duration: the text to show, e.g. `value.strftime("%H:%M")`;
- a `datetime` with a time zone is written as ISO text; for an Excel date cell
  pass the local time without its zone, `value.astimezone(zone).replace(tzinfo=None)`.

It needs a Kernel whose `list_export` has `is_plain_number`; an older build of the
same version number is refused at import.

## General export

A module contributes a `Dataset` to `reporting.datasets`: (code, typed columns,
filters, a permission, an `export_permission`, a `key`, an order ending with it
and a reader). The reader limits the rows to the `Viewer` asking. A person needs
both rights when they ask, when the file is made and when they download it.
`request_export` has the kernel's `export_dataset` write CSV or Excel (a
published `layout` and `version`, or chosen columns; further `parts` in the same
file), stores it through `dotmac-files` (the use `reporting.export`) and audits
it; `open_export` then `read_export` give the bytes to the requester only, until
it expires. The largest export is the kernel's `export.row_limit`. Above
`export.inline_row_limit`, or with parts, it is recorded as `waiting` and queued.
`export.keep_days` sets the expiry, applied by the `export_expiry` job. Compose
with `install_export_ports(ExportPorts(storage, viewer_for, events=...,
snapshot=...))`; the app also needs the display settings.

A waiting export is queued as the task `reporting:export` (lane `reports`); the
timers runner executes it. Filter values are deleted when the export expires and
are shown only to the asker and to `reporting.exports.administer`.

## General reports

A `ReportShape` is a dataset, filters, grouping and totals (`sum`, `min`, `max`;
every line also counts records). Modules contribute a `ReportDefinition` to
`reporting.reports`; people save views (`save_view`), shared only with
`reporting.views.share`. Money is totalled per currency and only when the dataset
names the currency column. `close_period` stores a finished period's figures,
which can never change; closing needs `reporting.periods.close` and the
dataset's `sees_all` permission, and reading them needs `sees_all`.

## Composing

The application says where files are kept (`dotmac_files.install_storage`);
with files composed, exports are kept in the first one, and without one the
application does not start. It may call `platform.install_platform_exports`
itself. The health page shows where exports are kept. It registers `emailing.export_attachment(storage)` for
`emailing.ATTACHMENT_KIND`. A report is sent by a person only: a link to a
colleague, the file to anybody else after it was shown. Nothing is sent on a
schedule but the notice that a saved report is due (`sending`), which carries no
figure.

## Screens

The manifest contributes a `staff` surface under `/reports`. An application
grants `reporting.reports.read` to open it, `reporting.views.share` to share a
view, `reporting.periods.close` to close a period and
`reporting.exports.administer` to see everybody's export requests. Each
dataset's own permissions still decide what is seen. There is no chart: the
shared chart draws lines over time and report lines are groups.
