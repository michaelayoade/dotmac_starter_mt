"""A file's road through the import pages' own handlers, as one person of a
small application presses them, and their worker.

The handlers ask the person's rights of the database, as when a page calls them;
the queued work is carried out here by its own job. Written new, not run.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Sequence
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from dotmac_imports import host, pages, tasks
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode
from dotmac_imports.kinds import get_kind
from dotmac_imports.models import ImportRun
from dotmac_imports.values import Formats
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.person_now import person_now
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import tenant_session

from tests.scenarios.reference_app import Company

PAYMENTS = "billing.payments"
CUSTOMERS = "customers.account"


def downloaded(browser: Any, code: str) -> list[dict[str, str]]:
    """The list's own "Export" as CSV, by its address, signed in."""
    got = browser.get(f"/admin/lists/{code}/export?format=csv")
    assert got.status_code == 200, (code, got.status_code)
    return list(csv.DictReader(io.StringIO(got.content.decode("utf-8-sig"))))


def money(cell: str) -> Decimal:
    """An amount cell without its currency mark and thousands separators."""
    return Decimal(re.sub(r"[^0-9.\-]", "", cell))


class Loading:
    def __init__(self, app: Company, email: str) -> None:
        self.app, self.email = app, email
        (self.me,) = app.here.person(email)

    def ask(self, page: Any, *given: Any, **more: Any) -> Any:
        """One handler of the pages, as this person."""
        with self.app.person(self.email) as ctx:
            at = pages.Person(
                ctx.db,
                host.the_host(),
                ImportCaller(
                    ctx.tenant_id, self.me, partial(person_now, audience=STAFF)
                ),
                "Made-up loader",
            )
            return page(at, *given, **more)

    def worker(self, run_id: UUID) -> None:
        sessions = SimpleNamespace(
            transaction=lambda: tenant_session(self.app.engine, self.app.organisation)
        )
        with job_run("imports.advance"):
            tasks.advance(
                sessions,
                tasks.RunArgs(run_id=run_id),
                SimpleNamespace(tenant_id=self.app.organisation),
            )

    def tried(self, code: str, rows: Sequence[dict[str, str]], **choices: str) -> UUID:
        """A file with the kind's own headings is sent and checked: the preview.
        Nothing of it is saved yet."""
        headings = {f.name: f.heading for f in get_kind(code).fields.fields}
        out = io.StringIO()
        written = csv.writer(out, lineterminator="\n")
        written.writerow(headings[name] for name in rows[0])
        written.writerows(row.values() for row in rows)
        begun = self.ask(
            pages.begin,
            kind_code=code,
            upload=pages.Upload("made-up.csv", out.getvalue().encode()),
            mode=ImportMode.ALL_OR_NOTHING.value,
            sheet="",
            heading_row=1,
            formats=Formats("iso", "point"),
            choices=choices,
        )
        assert not begun.match, "the kind's own headings were not matched"
        self.worker(begun.run_id)
        return begun.run_id

    def load(self, checked: UUID) -> None:
        """ "Import", after the preview."""
        self.worker(self.ask(pages.import_checked, checked, "", 0))

    def figures(self, run_id: UUID) -> tuple[int, int, int]:
        """Rows the run's page says are good, refused and skipped."""
        with self.app.person(self.email) as ctx:
            run = ctx.db.get(ImportRun, run_id, populate_existing=True)
            return run.ok_rows, run.failed_rows, run.skipped_rows

    def reasons(self, run_id: UUID) -> list[str]:
        """The reason written beside each refused row, in the file to take."""
        body = self.ask(pages.rejected_rows, run_id).body.decode("utf-8-sig")
        return [row["Reason"] for row in csv.DictReader(io.StringIO(body))]
