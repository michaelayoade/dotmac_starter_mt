"""The month that ended, written off by itself where an organisation switched it
on. It books money, so it is off until then.

A month is prepared once: a run somebody cancelled or reversed is not made
again. Where another person must book a write-off, the run is prepared and left
for them."""

from __future__ import annotations

import logging
import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_assets.books import first_of_month, last_day, prepare_write_off_run
from dotmac_assets.models import AssetBook, BookKind, WriteOffRun
from dotmac_assets.service import AssetConflict, today
from dotmac_assets.settings import AUTOMATIC_WRITE_OFF, SECOND_PERSON_WRITE_OFF
from dotmac_assets.writeoff import Period, year_end

_log = logging.getLogger(__name__)

#: A run no person prepared.
NO_PERSON: Final = UUID(int=0)


class _Nothing(Exception):
    """No asset is written off that month: no run is kept."""


def _prepare(
    db: Session, tenant_id: UUID, month: date, money: str, book_kind_id: UUID | None
) -> UUID | None:
    try:
        with db.begin_nested():
            run = prepare_write_off_run(
                db,
                tenant_id=tenant_id,
                month=month,
                currency=money,
                actor_id=NO_PERSON,
                book_kind_id=book_kind_id,
            )
            if not run.total:
                raise _Nothing
    except _Nothing:
        return None
    except AssetConflict as refused:
        _log.warning("write-off of %s %s not prepared: %s", money, month, refused)
        return None
    return run.id


def write_off_job(db: Session, scope: Any, run_context: Any) -> Any:
    tenant_id = scope.tenant_id
    made = booked = 0
    if resolve(db, AUTOMATIC_WRITE_OFF, tenant_id=tenant_id):
        now = datetime.now(UTC)
        day = today(db, tenant_id)
        month = first_of_month(first_of_month(day) - timedelta(days=1))
        # one run per currency and kind of book (None: the ledger's)
        wanted = {
            (row.currency_code, row.book_kind_id)
            for row in db.execute(
                select(AssetBook.currency_code, AssetBook.book_kind_id)
                .where(
                    AssetBook.tenant_id == tenant_id,
                    AssetBook.status == "active",
                    AssetBook.start_on <= last_day(month),
                    # a kind that has ended is run no more
                    or_(
                        AssetBook.book_kind_id.is_(None),
                        AssetBook.book_kind_id.in_(
                            select(BookKind.id).where(
                                BookKind.tenant_id == tenant_id,
                                BookKind.active.is_(True),
                            )
                        ),
                    ),
                )
                .distinct()
            )
        }
        # a kind written off by the year is run for the last year that ended
        starts = {
            row.id: row.year_start_month or 1
            for row in db.execute(
                select(BookKind.id, BookKind.year_start_month).where(
                    BookKind.tenant_id == tenant_id, BookKind.period == Period.YEAR
                )
            )
        }

        def of(book_kind_id: UUID | None) -> date:
            if book_kind_id not in starts:
                return month
            end = year_end(month, starts[book_kind_id])
            return end if end == month else end.replace(year=end.year - 1)

        done = {
            (row.currency_code, row.book_kind_id)
            for row in db.execute(
                select(
                    WriteOffRun.currency_code,
                    WriteOffRun.book_kind_id,
                    WriteOffRun.month,
                ).where(
                    WriteOffRun.tenant_id == tenant_id,
                    WriteOffRun.month.in_({month, *map(of, starts)}),
                )
            )
            if row.month == of(row.book_kind_id)
        }
        job = running_job() or ""
        ctx = ListContext(db, tenant_id, None, job, now, audience=STAFF)
        person_books = resolve(db, SECOND_PERSON_WRITE_OFF, tenant_id=tenant_id)
        for money, book_kind_id in sorted(wanted - done, key=str):
            run_id = _prepare(db, tenant_id, of(book_kind_id), money, book_kind_id)
            if run_id is None:
                continue
            made += 1
            if person_books:
                continue
            try:
                with db.begin_nested():
                    carry_out(
                        ctx,
                        WriteOffRun,
                        "book",
                        run_id,
                        key=Key("job", f"write-off:{run_id}"),
                    )
                booked += 1
            except DomainError as refused:
                # the draft stays for a person, who is told why on booking it
                _log.warning("write-off %s not booked: %s", run_id, refused)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(
        detail="written off", counters={"prepared": made, "booked": booked}
    )
