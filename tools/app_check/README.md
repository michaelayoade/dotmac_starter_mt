# dotmac-app-check

One command that compares an app with the Starter standard and lists what
differs. It reads the app's source and lock file; it never imports, starts or
changes the app. A database is read only when two disposable test databases are
named.

    pip install "<starter checkout>/tools/app_check"
    dotmac-app-check path/to/app --git-ref HEAD --json report.json

What a job, a pattern or a part looks like is data in `rules.toml`; what the
standard is (module versions, their tables, building blocks, environment names)
is data in `standard.json`, written by `tools/build_app_standard.py`.

## Scripts

Every script and entry point has one kind. Only two may stay scripts: a
developer check, and one-time work with an end date and an owner. Everything
else is a difference that names where it belongs, and one-time work past its
date always fails: it is never recorded or excused.

A script says its kind in its first lines:

    # script-kind: developer-check
    # script-kind: demo-data
    # script-kind: one-time ends=2027-01-31 owner=billing-team

Without that, the kind is taken from evidence (what it imports and runs, a
schedule that names it, the workflow, compose file or Makefile target that calls
it). No evidence, or evidence for two kinds, is "unclassified". The kinds and
the evidence are in `rules.toml`. A list written before this check existed takes
it in once with `--record-check scripts`.

`demo-data` does not pass either. It tells the number check that a value the
script makes up in a column stated as typed or from outside is no issuing; in a
column a series fills it still is. Only a script in a script folder can say it,
and only while nothing but checks, tests and other demo data runs or imports it:
a schedule, a deployment file, the app or another script that does so ends it.

## Health and alerts

An app not built by `create_app` must `register_check(name,
columns_readable(...))` for its tables and name it in
`MONITORING_REQUIRED_CHECKS`, or the check fails; this one is never recorded or excused. Alert rules are read from
the app's deploy and monitoring files: a time above the histogram's last bucket,
or a `task` label that is not a job's recorded name, is a difference.
Commented-out settings count for nothing. Error reports and tracing stay off
until reviewed: switching either on is a difference.

## Database error texts

An app must take row values out of database error texts
(`dotmac_kernel.database_errors`): by starting through `create_app`, or by one
of `cleaning_calls` in `rules.toml`. Named differences: the application, an
`alembic/env.py` without the call, and a script that makes its own engine
without it. Developer checks and demo data hold made-up rows and are left out.

## The Numbering job

Code counts as making a number by what it does, whatever it is called: one more
than (or `+= 1` on) a highest value or a count read from the database, in
Python or SQL; a kept counter moved on; a sequence asked with `nextval`; or a
code's letters with a number counted there or filled with zeros. Positions
within a record (versions, lines, sort order) are no document numbers.

A name alone does not make a maker. A matched function is left out when it
makes nothing and only asks `dotmac_numbering`, directly or through app
functions that only ask, or reads the list of columns in `app-numbers.toml`.
One named for a revision (`..._version_number`) or `series_...` in a file that
has nothing to do with numbering is left out when it writes no text, stores
nothing and draws nothing by chance. A file that only migrations import is part
of the migrations. With `--columns`, a declared table the database no longer
has does not count.

A code's letters followed by a row's id cut short (`[:8]`, `split("-")[0]`) is
a number made by hand, unless the text is only compared or looked up. What it
goes into changes nothing: a name, title or label is read like a number.

An id cut short (front, end or a part of it) in a template or in text made in
Python counts under Numbering when a person reads it as a number: marked `#`,
`No.`, `Number` or `Reference`, directly after or under the name of a kind of
document, or where a missing number would stand (`cut-id`). The others,
including those labelled as an ID, are listed as `cut-id-shown`: they do not
count, and the list may only shrink. The cut is also followed through a second
name, a helper that cuts what it is given, the `slice` filter, `x-text` and
`{% set %}`. A record without a number of its own shows
a name, a date or "Open".

Not seen by the code part: a code made from a clock or from a whole id, which
counts nothing, or from a cut id that is passed on before the letters are put
in front of it.

## Numbers

The proof that no number is made by hand is the result, not the code. With
`--columns` the check reads the app's freshly migrated test database
(`APP_CHECK_DATABASE_URL`, read only): every column a sequence or trigger fills,
and every text or whole-number column named for a number, code, reference or
login, or unique text, that does not point at another table. Each is answered
for in `app-numbers.toml`:

    series_codes = "app/numbering.py::SequenceType"   # the declared series

    [[column]]
    name = "sales.invoice.invoice_number"
    series = "SALES_INVOICE"    # a code declared there

    [[column]]
    name = "sales.invoice.bank_reference"
    source = "received"         # from outside; or typed, technical-key,
                                # version-of-parent
    reason = "as printed by the bank"

`version-of-parent` is for what the app counts by hand within one record: a
version, an attempt, a line, a period. The database has to prove it: a whole
number under one unique rule of exactly a reference to its parent (never empty)
and itself. A tenant or organisation is no parent. It is refused when its name
is no counting word (`step_name` in `rules.toml`), because that nobody is shown
a number cannot be read from code. It is also refused when a sequence fills it,
when it is made by chance, and when it is quoted like a document's number:
`POL-{version_number}`, or filled with zeros to three figures or more. "Version
3" and "P07" are allowed.

A field named for a version that its own row raises (`row.version += 1`) is a
technical key, unless it is quoted or given to a document as its number.

An unanswered column, an unknown series, a vanished column, a missing reason and
a file that cannot be read fail. Without `--columns` Numbering never counts as
moved. Lines that look like making a number are listed as a help for whoever
answers; they prove nothing, except that one which fills a column said to be
typed or received, or filled by a series, is reported. In a column of a series a
clock value is not, because a series is asked with a date. For a technical key
only one more than the highest is, not a place in a loop or list that starts
there. A line that does not show its table counts for the tables its file names,
and for every table with that column when it names no table. Not seen: such a
line in a file that names only other tables, a value handed on by position,
`setattr`, SQL `UPDATE ... SET`, and a helper in another file that is not named
for the column. A list written before this check takes it in once with
`--record-check numbers`.

## The package set

A package set comes with its list, `starter-set.json`: for every wheel the
package, version, source commit and sha256. The app commits that list in its
root beside its lock file. The `versions` check then requires every Starter
package in the lock to be in the list at that version, with no file hash the
list does not have, and the whole list to come from one source commit:

```json
{"packages": [{"package": "dotmac-kernel", "version": "0.1.0a113+dev.g1234567",
  "source_commit": "1234567...", "file": "dotmac_kernel-...whl",
  "sha256": "64 hex digits"}]}
```

Every `dotmac-` package locked to a file is compared, known to the standard or
not. A lock holding a wheel from a set (a version with `+` and a file hash)
without the list is a difference that names what cannot be checked. A list that
is there and empty, broken or not a list of files is a difference too.

## The Exports job

Used is a call, not an import: of one of the export gate's functions in
`dotmac_kernel.list_export`, or of an export function of `dotmac_reporting`.
An app that also exports in the background (a task named for an export) is used
only with the second.

A call in the source is not enough. The app keeps `tests/test_export_answers.py`,
which wraps the app in `dotmac_kernel.testing.file_answers.FileAnswers`, asks
every route, and calls `check`. The helper reads the routes from the app, so
every route must answer 2xx, redirect where `redirects` says it does, or be a
route other than GET listed in `no_file`. `other` names single routes that
answer with a stored file or a template; there are no prefixes. Pass `--run-export-test` (with `--python`) to run it: without a
pass the job is not used.

A script that writes files is left to the script rule only when nothing starts
it on its own: no product code, schedule, compose file, image command, timed
workflow, service file, shell loop or project command.

A definition matched by its name alone is left out only on proof: it makes no
bytes, starts no task, keeps no file, answers with no file but the gate's, and
calls nothing in the app that writes or keeps one. A class that only declares
fields passes. A definition named for a PDF with nothing of a sheet in it is the
PDF job's.

A writer counts however it is written: CSV and workbook libraries under any
import name (csv, openpyxl, xlsxwriter, xlwt, tablib, pyexcel), named for a
later call or subclassed, a spreadsheet `media_type` on any call or class, the kernel's own writers beside the gate, cells joined into lines,
a workbook made from XML, a spreadsheet or CSV media type answered or stored by
hand, files made in the browser, and `scripts/`.

The job is about files the app hands to people. A script that writes one for the
person at the keyboard is the script rule's business: it is listed, not counted,
when it says its kind in its first lines, nothing outside the script folders
imports or names it, directly or through another script or helper, and no
schedule starts it. Any other writing script counts.

Shown and not counted: the places where app code gives the gate its own columns
or headings.

What reading cannot prove, the app proves with a test in the running app: every
answer that is a file came through the gate, or is a stored file, a PDF or a
template. A route not reached by the test fails it.

## Known differences

`--record` writes `app-check-baseline.json` once. After that a difference that
is not in it fails, and so does a recorded one that has gone or shrunk until
`--shrink` removes it: the list only gets shorter. CI also passes
`--against <base branch's baseline>`, which refuses a list that grew.

The only hand-written section is `excused`: each entry needs `id`, `reason` and
`owner`, or the check refuses to run.

Route ownership is read from the source by default. `--import-routes
app.main:app --python <app's interpreter>` imports the app instead and reads its
real route table; that runs the app's code, so use it only where that is safe.
Routes added while the app starts up are not seen. A list recorded one way is
not compared the other way.

Exit status: 0 no new difference, 1 differences, 2 the check could not run.

## Limits

Counted for a job are the lines of the definitions that match its signature in
`rules.toml` (the class or function with its decorators, the table), and a whole
file only when all of it belongs to the mechanism. Places elsewhere that still
use those definitions are shown separately as calls. A job has moved when its
module is used and both are zero. Counts are estimates; calls made through a
variable are not seen. A script
reached only through a name built while running is not seen as called. Route
ownership is read from literal prefixes. Screens are read from templates only.

## Inbox

An app that locks `dotmac-inbox` declares `messaging.receive.v1`
(`dotmac_inbox.integrator.receive_contract`) and, where it also locks
`dotmac-ticketing`, the `conversation` link kind
(`dotmac_inbox.ticket_link.install`, or `LINK` among its own ticketing ports).
Either one missing is never recorded or excused.
