"""What the two small applications of the reference transaction share: one
installation, its people made by its own pages, and a press made by one of them
with the rights their roles give, asked of the database as live. What a page of
the application sets is pressed on that page. Written new, not run.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel import role_rights
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import as_signed_in, job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import JobOutcome, resolve_job_handler
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_pages import field_token
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.web_surfaces import STAFF
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from tests.scenarios import staff_road as road

ADMIN = ("administrator", "admin")
#: What one process of a run leaves for the next, as JSON.
State = dict[str, Any]
#: role of the standard pack -> the person who holds it in these walks
PEOPLE = {
    "receivables_clerk": road.CLERK,
    "head_of_finance": road.LEAVER,
    "accountant": "acc@example.test",
}

#: The history lines the case counts: the commands that move money, by name,
#: and the two buttons a person presses for it.
_COMMANDS = (
    "billing.invoice.issue",
    "billing.payment.receive",
    "billing.payment.spread",
    "billing.payment.bounce",
)
_PRESSED = ("record_payment", "bounced")


def days() -> tuple[datetime, datetime]:
    """The day of the invoice and receipt, and the next, of the reversal. Both in
    a month that is over (``books.closing_day``, worked out once for all processes
    and given as ``REFERENCE_DAY``), at ten in the morning UTC: far from midnight
    there and in the company's zone, so a day is one day in both."""
    first = date.fromisoformat(os.environ["REFERENCE_DAY"])
    return (
        datetime.combine(first, time(10), UTC),
        datetime.combine(first + timedelta(days=1), time(10), UTC),
    )


def month_start() -> str:
    """From when the VAT's rate and category hold, and the books file it."""
    return days()[0].date().replace(day=1).isoformat()


class Company:
    """One installation, as the walks' presses take it (`acting`)."""

    def __init__(self, here: road.Installation) -> None:
        self.here = here
        self.engine = here.engine
        self.organisation = here.organisation()
        #: the day a press is made on; None: now
        self.now: datetime | None = None

    @contextmanager
    def person(self, email: str) -> Iterator[ListContext]:
        (who,) = self.here.person(email)
        with tenant_session(self.engine, self.organisation) as db:
            rights = role_rights.held_codes(db, self.organisation, who)
            as_signed_in(db, db.get(Party, who))
            ctx = ListContext(
                db,
                self.organisation,
                SimpleNamespace(id=who),
                str(who),
                self.now or datetime.now(UTC),
                rights,
                audience=STAFF,
            )
            yield ctx

    @contextmanager
    def acting(self, name: str, role: str) -> Iterator[ListContext]:
        """The person who holds ``role``; ``admin``: the first administrator."""
        with self.person(PEOPLE.get(role, road.ADMIN)) as ctx:
            yield ctx


class _JobRun(SimpleNamespace):
    """What the timers hand a job about one run. A handler reads ``JobOutcome``
    from the module its runner's context class is in."""

    __module__ = "dotmac_kernel.jobs"


def job_made(app: Company, module: ModuleManifest, code: str) -> JobOutcome:
    """One run of a module's own job, now, with the session and the rights it
    declares, as the timers start it."""
    (spec,) = (one for one in module.jobs if one.code == code)
    now = datetime.now(UTC)
    context = _JobRun(
        tenant_id=app.organisation,
        module_code=module.code,
        job_code=code,
        generation=1,
        timer_id=uuid4(),
        idempotency_key=f"walk:{uuid4().hex}",
        attempt=1,
        scheduled_for=now,
        started_at=now,
    )
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(app.engine, app.organisation)
    )
    scope, run = TenantScope(app.organisation), resolve_job_handler(spec)
    assert not spec.snapshot, "it asks for one moment: not run here"
    with job_run(f"{module.code}.{code}"):
        if spec.mode == "own_session":
            done = run(sessions, scope, context)
        else:
            with sessions.transaction() as db:
                done = run(db, scope, context)
    assert isinstance(done, JobOutcome)
    return done


def move_in(
    here: road.Installation, link: str, roles: tuple[str, ...]
) -> tuple[TestClient, Company]:
    """Steps 1 and 2, by the pages: the first administrator, the standard pack,
    the company's details, and one person for each role."""
    admin = here.first_sign_in(road.ADMIN, link)
    pack = "/admin/access/role-pack"
    applied = here.send(
        admin,
        here.open(admin, pack),
        pack,
        pressing="Apply",
        own_code=here.code(road.ADMIN),
    )
    assert applied.status_code == 303, "the pack was not applied"
    road.company_details(here, admin, "Made-up Company", publish=True)
    zone_and_currency(here, admin)
    for role in roles:
        hire(here, admin, PEOPLE[role], role)
    return admin, Company(here)


def set_on_page(
    here: road.Installation,
    client: TestClient,
    page: str,
    why: str,
    values: Mapping[str, str],
) -> None:
    """Settings typed on their page and saved. ``values``: "area.key" -> value."""
    address = f"/admin/settings/page/{page}"
    boxes: dict[str, str] = {}
    for name, value in values.items():
        area, key = name.rsplit(".", 1)
        boxes[f"v_{field_token(area, key)}"] = value
    saved = here.send(client, here.open(client, address), address, **boxes, reason=why)
    assert saved.status_code == 303, (page, saved.status_code)
    assert saved.headers["location"].endswith("saved=1"), "not saved at once"


def zone_and_currency(here: road.Installation, client: TestClient) -> None:
    set_on_page(
        here,
        client,
        "settings.regional",
        "Where the company is",
        {
            "display.timezone": "Africa/Lagos",
            "display.currency": "NGN",
            "display.country": "NG",
        },
    )


def vat_from_here(here: road.Installation, client: TestClient) -> None:
    """From when the books file the VAT: the same day is set in both."""
    set_on_page(
        here,
        client,
        "tax.returns",
        "The books file the VAT",
        {"tax.returns_filed_from": month_start()},
    )


def register(app: Company) -> tuple[Decimal, int]:
    """(VAT in the tax register, one taken back the other way; how many)."""
    from dotmac_tax.models import TaxDeterminationSet

    with tenant_session(app.engine, app.organisation) as db:
        sets = db.scalars(
            select(TaxDeterminationSet).where(
                TaxDeterminationSet.tenant_id == app.organisation
            )
        ).all()
        net = sum(
            (-one.tax_amount if one.sent_back else one.tax_amount for one in sets),
            Decimal(0),
        )
    return net, len(sets)


def hire(
    here: road.Installation, admin: TestClient, email: str, role: str = ""
) -> UUID:
    assert road.new_user(here, admin, email, "Made").status_code == 303
    (person,) = here.person(email)
    if role:
        given = here.press(
            admin,
            f"{road.USERS}/form/give_role/{person}",
            own=road.ADMIN,
            role=str(here.role(role)),
            reason="Their work",
        )
        assert given.status_code == 303, f"{role} was not given"
    return person


def history(app: Company, **named: str) -> list[tuple[str, str]]:
    """Sorted (what was done, on which record) of the whole company's lines for
    the money commands and buttons. A record is called by its name in
    ``named``; any other is "another"."""
    names = {value: name for name, value in named.items()}
    with app.acting(*ADMIN) as ctx:
        rows = ctx.db.execute(
            select(AuditEvent.action, AuditEvent.details, AuditEvent.entity_id).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.action.in_((*_COMMANDS, "list.action")),
            )
        ).all()
    found = []
    for action, details, record in rows:
        if action == "list.action":
            action = (details or {}).get("action")
            if action not in _PRESSED:
                continue
        found.append((action, names.get(record, "another")))
    return sorted(found)


def balances(app: Company) -> dict[str, Decimal]:
    """Debit less credit of **every** account of the books that isn't nought, by
    the account's name; debit equals credit over all and within each entry. Of
    the entries that stand in the books, not of a draft."""
    from dotmac_accounting.contracts import JournalStatus
    from dotmac_accounting.models import Account, JournalEntry, JournalLine

    with app.acting(*ADMIN) as ctx:
        rows = ctx.db.execute(
            select(
                Account.name,
                func.sum(JournalLine.debit),
                func.sum(JournalLine.credit),
            )
            .join(
                Account,
                (Account.tenant_id == JournalLine.tenant_id)
                & (Account.id == JournalLine.account_id),
            )
            .join(
                JournalEntry,
                (JournalEntry.tenant_id == JournalLine.tenant_id)
                & (JournalEntry.id == JournalLine.journal_id),
            )
            .where(
                JournalLine.tenant_id == ctx.tenant_id,
                JournalEntry.status.in_((JournalStatus.POSTED, JournalStatus.REVERSED)),
            )
            .group_by(Account.id, Account.name)
        ).all()
        unbalanced = ctx.db.scalars(
            select(JournalEntry.number).where(
                JournalEntry.tenant_id == ctx.tenant_id,
                JournalEntry.total_debit != JournalEntry.total_credit,
            )
        ).all()
    assert not unbalanced, unbalanced
    assert sum(debit for _, debit, _ in rows) == sum(credit for *_, credit in rows)
    return {name: debit - credit for name, debit, credit in rows if debit != credit}


def amounts(**said: str) -> dict[str, Decimal]:
    return {name: Decimal(value) for name, value in said.items()}


def confirm_after_restore(backup_at: str) -> None:
    """The server operator's two commands on a database that was put back, as
    typed: the pause with the backup's time, the dry run, the confirmation."""
    from dotmac_kernel import app_keys

    app_keys.pause(datetime.fromisoformat(backup_at))
    shown = app_keys.confirm_restore()
    assert shown.paused
    app_keys.confirm_restore(
        pause=shown.pause,
        answers=[(road_, True) for road_, (_, since) in shown.roads.items() if since],
        access_checked=True,
        apply=True,
    )
