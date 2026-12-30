"""A bank statement is loaded as staff load it: the file is chosen on the new
import page, checked, and saved by the run page's button. The person is an
accountant signed in at a browser.

Stood in for, as the import walks do: the folder the file is kept in, and the
worker, whose step the walk runs itself.
"""

from __future__ import annotations

import csv
import io
import tempfile
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from dotmac_banking.models import BankStatement
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import host, tasks
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.testing.commands import planted, tenant_session
from sqlalchemy import select

from tests.scenarios.browser import browsers
from tests.scenarios.browser_forms import Chosen, forms_of
from tests.scenarios.people import Cast
from tests.scenarios.second_step import signs_in_as

#: ``banking.statement.import`` is the accountant's in the pack.
CLERK = ("statement clerk", "accountant")

_IMPORTS = "/admin/imports"


def statement_loaded(
    cast: Cast,
    account: UUID,
    number: str,
    lines: Sequence[tuple[date, str, str, Decimal]]
    | Sequence[tuple[date, str, str, Decimal, str]],
    *,
    opening: Decimal,
    closing: Decimal,
    period: tuple[date, date] | None = None,
    again: bool = False,
) -> None:
    """A line is (day, the bank's id, description, amount: in above nought, out
    below, and a reference where there is one). The balances are typed as the
    statement shows them. ``again``: the walk has loaded this one already."""
    said = io.StringIO()
    rows = csv.writer(said, lineterminator="\n")
    rows.writerow(("Date", "Id at the bank", "Description", "Amount", "Reference"))
    for day, bank_id, words, amount, *reference in lines:
        said_as = reference[0] if reference else ""
        rows.writerow((day.isoformat(), bank_id, words, str(amount), said_as))
    given = {
        "file": Chosen(f"{number}.csv", said.getvalue().encode()),
        "choice_account": str(account),
        "choice_number": number,
        "choice_opening_balance": str(opening),
        "choice_closing_balance": str(closing),
        "date_order": "iso",
        "decimal_sign": "point",
    }
    if period:
        given["choice_period_from"] = period[0].isoformat()
        given["choice_period_to"] = period[1].isoformat()

    def work(address: str) -> str:
        """The worker's step for the run this answer goes to; its page."""
        run = UUID(address.rstrip("/").rsplit("/", 1)[1])
        with job_run("imports.advance"):
            tasks.advance(
                SimpleNamespace(
                    transaction=lambda: tenant_session(cast.engine, cast.organisation)
                ),
                tasks.RunArgs(run_id=run),
                SimpleNamespace(tenant_id=cast.organisation),
            )
        return f"{_IMPORTS}/run/{run}"

    def held() -> list[UUID]:
        with cast.staff("setup", frozenset()) as ctx:
            return list(
                ctx.db.scalars(
                    select(BankStatement.id).where(
                        BankStatement.account_id == account,
                        BankStatement.statement_ref == number,
                    )
                )
            )

    # a statement held before this load would pass the check after it
    assert bool(held()) == again, "held already" if not again else "not held before"
    with tempfile.TemporaryDirectory() as folder:
        kept = LocalDiskStorageProvider(Path(folder))
        with planted(host, "application_storage", lambda: kept), browsers(cast) as more:
            mine = more()
            signs_in_as(cast, mine, CLERK)
            page = mine.open(f"{_IMPORTS}/new?kind=banking.statement")
            checked = mine.send(page, f"{_IMPORTS}/new", **given)
            assert checked.status_code == 303, "the file was not taken"
            assert "/match" not in checked.headers["location"], "columns unmatched"
            run = work(checked.headers["location"])
            shown = mine.open(run)
            # a statement that is held already leaves nothing to save
            if any(
                f.goes_to(f"{run}/import", str(shown.url)) for f in forms_of(shown.text)
            ):
                saved = mine.send(shown, f"{run}/import")
                assert saved.status_code == 303, "the run was not saved"
                work(saved.headers["location"])
    assert len(held()) == 1, "the statement is not held"
