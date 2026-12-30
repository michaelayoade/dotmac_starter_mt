"""The job that runs the money checks, the page of what they found, its health.

The checks are the owners' (`dotmac_kernel.money_checks`); what the ledger lacks
there is added here. Nothing on this page repairs anything.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
    aware,
)
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.money_checks import (
    MoneyCheck,
    money_checks,
    register_money_checks,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from dotmac_accounting.models import (
    SCHEMA,
    MoneyCheckRun,
    MoneyException,
    MoneyFindingSolved,
)

_STALE = timedelta(days=2)
#: The daily ones of the relationship design's twelve; the rest are test helpers.
_DAILY: Final = (1, 2, 3, 4, 6, 7, 8, 9, 12)
register_money_checks(
    MoneyCheck(
        "ledger.journal_not_posted",
        2,
        "accounting",
        "accounting.journal.post",
        "Post or void the journal.",
        f"""
        SELECT id AS record, posting_date AS since,
               total_debit_functional AS amount
        FROM {SCHEMA}.journal_entries
        WHERE tenant_id = :tenant_id
          AND status IN ('DRAFT', 'SUBMITTED', 'APPROVED')
          AND posting_date < :today
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="accounting.journal",
    ),
    MoneyCheck(
        "ledger.booking_waiting",
        2,
        "accounting",
        "accounting.journal.post",
        "Reopen the month or set the account, then send it again.",
        f"""
        SELECT owner || ' ' || document_kind || ' ' || document_id AS record,
               day AS since, amount
        FROM {SCHEMA}.refused_bookings
        WHERE tenant_id = :tenant_id AND settled_at IS NULL
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
)


register_money_checks(
    MoneyCheck(
        "ledger.foreign_payment_not_settled",
        2,
        "accounting",
        "accounting.journal.reverse",
        "Reverse the payment and record it against its document.",
        f"""
        SELECT e.source_owner || ' ' || e.source_document_kind || ' '
               || e.source_document_id AS record, u.day AS since, u.amount
        FROM {SCHEMA}.unsettled_payments u
        JOIN {SCHEMA}.journal_entries e
          ON e.tenant_id = u.tenant_id AND e.id = u.journal_id
        WHERE u.tenant_id = :tenant_id AND e.status = 'POSTED'
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
)


#: Checks whose line says, after ": ", what may move while the finding stays.
_BY_PLACE: Final = ("ledger.figure_", "ledger.tax_account_rest")


def _finding(check_code: str, record: str) -> str:
    """What makes a line the same finding from one run to the next."""
    return record.partition(": ")[0] if check_code.startswith(_BY_PLACE) else record


def _keep_solved(
    db: Session, check: MoneyCheck, before: Any, found: Any, on: date
) -> None:
    """What was found and no longer is, kept as it was last said."""
    still = {_finding(check.code, row.record[:255]) for row in found}
    db.add_all(
        MoneyFindingSolved(
            tenant_id=line.tenant_id,
            check_code=line.check_code,
            owner=line.owner,
            record_id=line.record_id,
            what=line.what,
            solve=line.solve,
            solver_right=line.solver_right,
            since=line.since,
            amount=line.amount,
            solved_on=on,
        )
        for line in before
        if _finding(check.code, line.record_id) not in still
    )


def _day(value: Any) -> date | None:
    return value.date() if isinstance(value, datetime) else value


def run_checks(db: Session, tenant_id: UUID, *, now: datetime) -> dict[str, int]:
    """Run every registered check and replace what each found before. A check
    that fails says so and keeps its last findings. "Since" is the record's own
    day, or else the run that first found it."""
    counters = {"found": 0, "failed": 0}
    for check in money_checks():
        run = db.scalar(
            select(MoneyCheckRun).where(
                MoneyCheckRun.tenant_id == tenant_id,
                MoneyCheckRun.check_code == check.code,
            )
        )
        if run is None:
            run = MoneyCheckRun(
                tenant_id=tenant_id,
                check_code=check.code,
                owner=check.module,
                ran_at=now,
                found=0,
                failed=False,
            )
            db.add(run)
        run.ran_at = now
        mine = (
            MoneyException.tenant_id == tenant_id,
            MoneyException.check_code == check.code,
        )
        try:
            with db.begin_nested():
                found = check.find(db, tenant_id)
                before = db.scalars(select(MoneyException).where(*mine)).all()
                first = {line.record_id: line.since for line in before}
                _keep_solved(db, check, before, found, company_day(db, tenant_id, now))
                db.execute(delete(MoneyException).where(*mine))
                db.add_all(
                    MoneyException(
                        tenant_id=tenant_id,
                        check_code=check.code,
                        owner=check.module,
                        solver_right=check.right,
                        # the kind's own code: what its page is found by
                        record_kind=check.kind.rpartition(".")[2],
                        record_id=row.record[:255],
                        what=check.code.split(".", 1)[-1].replace("_", " "),
                        solve=check.solve,
                        since=_day(row.since)
                        or first.get(row.record)
                        or company_day(db, tenant_id, now),
                        amount=row.amount,
                    )
                    for row in found
                )
                db.flush()
        except Exception:  # one broken check must not hide the others
            run.failed = True
            counters["failed"] += 1
        else:
            run.failed = False
            run.found = len(found)
            counters["found"] += len(found)
        db.flush()
    return counters


def money_checks_job(session: Session, scope: Any, run_context: Any) -> Any:
    from dotmac_accounting.posting_jobs import _outcome

    counters = run_checks(session, scope.tenant_id, now=datetime.now(UTC))
    return _outcome(run_context, f"found {counters['found']}", counters)


def _lines(context: HealthContext) -> list[HealthLine]:
    db, tenant_id = context.db, context.tenant_id
    runs = {
        run.check_code: run
        for run in db.scalars(
            select(MoneyCheckRun).where(MoneyCheckRun.tenant_id == tenant_id)
        )
    }
    oldest = dict(
        db.execute(
            select(MoneyException.check_code, func.min(MoneyException.since))
            .where(MoneyException.tenant_id == tenant_id)
            .group_by(MoneyException.check_code)
        ).all()
    )
    by_number: dict[int, list[MoneyCheck]] = defaultdict(list)
    for check in money_checks():
        by_number[check.number].append(check)
    lines = [
        HealthLine(f"check {number}", "not here", UNKNOWN)
        for number in _DAILY
        if number not in by_number
    ]
    for check in money_checks():
        run = runs.get(check.code)
        since = oldest.get(check.code)
        at = (
            datetime.combine(since, datetime.min.time(), company_zone(db, tenant_id))
            if since
            else None
        )
        if run is None or run.failed or datetime.now(UTC) - aware(run.ran_at) > _STALE:
            value, state = "not run", NOT_WORKING
        else:
            value, state = str(run.found), NOT_WORKING if run.found else WORKING
        lines.append(HealthLine(check.code, value, state, since=at))
    return lines


HEALTH_SECTION = HealthSection(
    "accounting.money_checks",
    LocalizedText("accounting.health.money_checks", "Money checks"),
    _lines,
    order=60,
    alarm="workday",
    page="checks:money_exceptions",
)


__all__ = ["HEALTH_SECTION", "money_checks_job", "run_checks"]
