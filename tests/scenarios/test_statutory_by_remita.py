"""Statutory amounts are paid by a Remita reference. A salary run owes the tax
office, the pension office and the housing fund; a filed tax return stands for
stamp duty. The company lists its service types and confirms them, gets a
reference for what is owed, asks whether it is paid (first: not yet), and the
day job books what the provider says was paid. One reference was got outside and
one is said paid by a person, with why.

The connectors are the real Remita ones. Only their transport is replaced: what
Remita would answer is made up here and nothing is contacted. The connections are
set up by the integrator's own services, and what the job runner would run is run
here, one task after the other. Written new, not run.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from dotmac_accounting.contracts import SavePostingRules
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import save_posting_rules
from dotmac_connector_remita import RemitaPlugin
from dotmac_connector_remita.lookup import RemitaLookupConnector
from dotmac_integration import (
    checks,
    connections,
    connector_source,
    engine_context,
    lifecycle,
    payments,
    tasks,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.planes import bindings, deliveries
from dotmac_integration.task_args import CheckArgs, SendArgs
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Currency
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payments import references as payment_references
from dotmac_payments.models import PaymentReference
from dotmac_payroll import references as payroll_references
from dotmac_payroll import service
from dotmac_payroll.contracts import PayComponentInput
from dotmac_tax import references as tax_references
from dotmac_tax import returns
from dotmac_tax import service as tax_service
from dotmac_tax.books import RETURN_KEY, TAX_OWED, catalogue_data
from dotmac_tax.models import TaxPayment, TaxReturn
from sqlalchemy import select

from tests.scenarios import pay_structure
from tests.scenarios.books import _NoTaxKeys, open_books
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.name_check import app_key
from tests.scenarios.people import Cast, balance, reached_at
from tests.scenarios.roles import SETUP, TAX_OFFICER, TREASURY, of
from tests.scenarios.test_new_employee import _ACCOUNTS, _account, _last_day
from tests.scenarios.test_salaries_to_bank import PAY_OFFICER
from tests.scenarios.test_vat_return import _by_side, _NextMonth, _sale

__all__ = ["app_key"]

PAY = Decimal("100000.00")
#: code, what is kept from the salary, its ledger account, who it is owed to
DEDUCTIONS = (
    ("TAX", Decimal("8000.00"), "2310", "tax-office"),
    ("PENSION", Decimal("5000.00"), "2320", "pension-office"),
    ("HOUSING", Decimal("2000.00"), "2330", "housing-fund"),
)
PAYS = frozenset(
    {
        "payments.reference.read",
        "payments.reference.change",
        "payments.reference.mark_paid",
    }
)
LISTS = frozenset({"payments.service_type.change"})
OUTSIDE = "290000000007"
_API_KEY = "made-up-remita-" + "value"


class _Remita:
    """What Remita's server would answer; no network."""

    def __init__(self) -> None:
        self.amounts: dict[str, str] = {}
        self.paid = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "login.remita.net", request.url
        if request.method == "POST":
            rrr = f"28000000000{len(self.amounts) + 1}"
            self.amounts[rrr] = json.loads(request.content)["amount"]
            return httpx.Response(200, json={"statuscode": "025", "RRR": rrr})
        rrr = request.url.path.split("/")[-3]
        said: dict[str, str] = {"RRR": rrr, "status": "021"}
        if self.paid:
            said.update(
                status="00",
                amount=self.amounts[rrr],
                transactionId=f"T-{rrr}",
                paymentDate=f"{datetime.now(UTC).date().isoformat()} 10:00:00",
            )
        return httpx.Response(200, json=said)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E25")
def test_statutory_amounts_are_paid_by_reference(cast: Cast, app_key: None) -> None:
    remita = _Remita()
    transport = httpx.MockTransport(remita)
    registry = ConnectorRegistry(
        (
            RemitaPlugin(transport=transport),
            RemitaLookupConnector(transport=transport),
        )
    )

    def installed() -> ConnectorRegistry:
        return registry

    connector_source.install_connector_source(installed)
    try:
        # the worker reads the installed connectors itself, past the source
        with (
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
        ):
            _walk(cast, remita, registry)
    finally:
        connector_source.install_connector_source(None)


def _connect(
    cast: Cast,
    registry: ConnectorRegistry,
    connector: str,
    given: dict[str, str],
    capability: str,
) -> None:
    with cast.staff("setup", SETUP) as ctx:
        me = UUID(ctx.actor_id)
        connection = connections.save(
            ctx.db,
            tenant_id=ctx.tenant_id,
            registry=registry,
            connection_id=None,
            connector_key=connector,
            name=f"Made-up {connector}",
            given=given,
            allowed_range="",
            passwords={"api_key": _API_KEY},
            actor_party_id=me,
            reaches="real"
            if connections.asks_reaches(registry.plugin(connector).manifest)
            else "",
        )
        lifecycle.enable(ctx.db, connection, registry=registry, actor=ctx.actor_id)
        bound = bindings(ctx.tenant_id)
        row = ctx.db.scalars(
            select(bound).where(
                bound.installation_id == connection.id,
                bound.capability_id == capability,
            )
        ).one()
        lifecycle.set_binding_enabled(
            ctx.db,
            connection,
            row,
            registry=registry,
            enabled=True,
            actor=ctx.actor_id,
        )
        checks.set_answers(
            ctx.db,
            connection,
            offered=[capability],
            chosen=[capability],
            actor_party_id=me,
        )


def _sessions(cast: Cast) -> tuple[SimpleNamespace, SimpleNamespace]:
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )
    return sessions, SimpleNamespace(tenant_id=cast.organisation)


def _send_requests(cast: Cast) -> None:
    """The worker sends what was queued for the provider."""
    sessions, context = _sessions(cast)
    with sessions.transaction() as db:
        sent = deliveries(cast.organisation)
        waiting = list(
            db.scalars(
                select(sent.id).where(
                    sent.event_type == payments.REFERENCE_EVENT,
                    sent.state != "delivered",
                )
            )
        )
    for delivery in waiting:
        with engine_context.running_in_task():
            said = tasks.send(sessions, SendArgs(delivery_id=delivery), context)
        assert said["outcome"] == "delivered", said


def _answer_questions(cast: Cast) -> None:
    """The worker asks the provider every question that waits."""
    sessions, context = _sessions(cast)
    with sessions.transaction() as db:
        waiting = list(
            db.scalars(
                select(checks.TenantValueCheck.id).where(
                    checks.TenantValueCheck.tenant_id == cast.organisation,
                    checks.TenantValueCheck.status == checks.WAITING,
                )
            )
        )
    for check_id in waiting:
        said = tasks.value_check(sessions, CheckArgs(check_id=check_id), context)
        assert said["outcome"] != "not_checked", said


def _book_as_the_job_does(
    cast: Cast, module: str, book: Callable[..., None], args: type, ids: list[UUID]
) -> None:
    cast.run_job(module, f"{module}.ask_references")
    sessions, context = _sessions(cast)
    for one in ids:
        with job_run(f"{module}.book_reference"), sessions.transaction() as db:
            book(db, args(reference_id=one), context)


def _walk(cast: Cast, remita: _Remita, registry: ConnectorRegistry) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = datetime.now(UTC).date().replace(day=1)
    end = _NextMonth.today() - timedelta(days=1)

    # ── what is owed: a salary run, and a filed tax return ──────────────────
    definition = _sale(cast, held, key, _by_side)
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        for name, (code, group) in _ACCOUNTS.items():
            held.ids[name] = str(_account(ctx, held, name, code, group))
        for name, _, code, _ in DEDUCTIONS:
            held.ids[name] = str(_account(ctx, held, name, code, "owed"))
        bank_ledger = str(_account(ctx, held, "bank", "1010", "asset"))
        upsert_by_key(
            ctx.db,
            SettingDomain("payments"),
            payment_references.PAYER_EMAIL.key,
            "accounts@example.com",
            tenant_id=ctx.tenant_id,
        )
    _payroll(cast, held, key, first)
    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank_ledger},
        )
    _return_filed(cast, held, key, definition, first, end)
    _tax_posting_rules(cast, held, key)

    # ── the connections and the company's list of service types ─────────────
    _connect(
        cast,
        registry,
        "remita",
        {"merchant_id": "M1", "environment": "live", "settlement_currency": "NGN"},
        payments.REFERENCE_CAPABILITY,
    )
    _connect(
        cast,
        registry,
        "remita_lookup",
        {"merchant_id": "M1", "environment": "live"},
        payments.REFERENCE_STATUS,
    )
    with cast.staff("accounts", LISTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:type",
            "type",
            "payment_service_type",
            given={
                "biller": "Made-up revenue office",
                "name": "Statutory",
                "number": "4430731",
                "pays": "",
            },
        )
    with cast.staff("accounts", LISTS) as ctx:
        act(
            ctx,
            held,
            f"{key}:confirm",
            "type",
            "payment_service_type",
            "confirm",
            values={"against": "the biller's own list"},
        )

    officer = of(tuple(PAY_OFFICER), tuple(PAYS), ("payroll.statutory.pay",))

    def ask_for(receiver: str, amount: Decimal, got: str = "") -> str:
        with cast.staff("pay officer", officer) as ctx:
            ((owed, _),) = [
                x for x in payment_references.owed_choices(ctx) if receiver in x[1]
            ]
            make(
                ctx,
                held,
                f"{key}:ref:{receiver}",
                receiver,
                "payment_reference",
                given={
                    "owed": owed,
                    "paying": str(amount),
                    "paid_from": held.ids["bank"],
                    "service_type": held.ids["type"],
                    "got": got,
                },
            )
        return held.ids[receiver]

    def press(name: str, action: str, step: str, **values: str) -> None:
        with cast.staff("pay officer", officer) as ctx:
            act(
                ctx,
                held,
                f"{key}:{step}",
                name,
                "payment_reference",
                action,
                values=values or None,
            )

    def row(reference_id: str) -> tuple[str, str | None, bool]:
        with cast.staff("pay officer", officer) as ctx:
            found = ctx.db.get(PaymentReference, UUID(reference_id))
            return str(found.status), found.number, found.booked_at is not None

    # ── PAYE and pension: asked for, sent, asked about, booked by the job ───
    paye = ask_for("tax-office", DEDUCTIONS[0][1])
    pension = ask_for("pension-office", DEDUCTIONS[1][1])
    _send_requests(cast)
    for name in ("tax-office", "pension-office"):
        press(name, "check", f"{name}:number")
    _answer_questions(cast)
    for name in ("tax-office", "pension-office"):
        press(name, "check", f"{name}:not-yet")
    for reference_id in (paye, pension):
        status, number, booked = row(reference_id)
        assert (status, booked) == ("waiting", False) and number, "paid too early"
    remita.paid = True
    _answer_questions(cast)
    for name in ("tax-office", "pension-office"):
        press(name, "check", f"{name}:paid")
    _book_as_the_job_does(
        cast,
        "payroll",
        payroll_references.book_reference,
        payroll_references.BookReference,
        [UUID(paye), UUID(pension)],
    )
    for reference_id in (paye, pension):
        assert row(reference_id)[::2] == ("paid", True), "not booked"

    # ── the housing fund: got outside, and said paid by a person ────────────
    housing = ask_for("housing-fund", DEDUCTIONS[2][1], got=OUTSIDE)
    press(
        "housing-fund",
        "mark_paid",
        "housing:paid",
        day=datetime.now(UTC).date().isoformat(),
        why="The fund's receipt was seen",
    )
    assert row(housing) == ("paid", OUTSIDE, True)
    with cast.staff("pay officer", officer) as ctx:
        for name, _, _, _ in DEDUCTIONS:
            assert balance(ctx, held.ids[name]) == 0, f"{name} is still owed"
        assert balance(ctx, bank_ledger) == -sum(x[1] for x in DEDUCTIONS)
        assert not payment_references.owed_choices(ctx), "offered to be paid again"

    # ── stamp duty: the filed return's own page asks for the reference ──────
    with cast.staff(
        "tax payer",
        of(
            tuple(PAYS),
            ("tax.return.read",),
            ("tax.payment.read", "tax.payment.change"),
        ),
    ) as ctx:
        made = ctx.db.scalars(select(TaxReturn)).one()
        return_id = made.id
        carry_out(
            ctx,
            TaxReturn,
            "record_payment",
            return_id,
            key=f"{key}:stamp",
            values={
                "bank_account": held.ids["bank"],
                "amount": "4.50",
                "how": "reference",
                "service_type": held.ids["type"],
            },
        )
        stamp = str(
            ctx.db.scalars(
                select(PaymentReference.id).where(
                    PaymentReference.subject_id == return_id
                )
            ).one()
        )
        held.ids["stamp"] = stamp
    _send_requests(cast)
    press("stamp", "check", "stamp:number")
    _answer_questions(cast)
    press("stamp", "check", "stamp:paid")
    _book_as_the_job_does(
        cast,
        "tax",
        tax_references.book_reference,
        tax_references.BookReference,
        [UUID(stamp)],
    )
    status, number, booked = row(stamp)
    assert (status, booked) == ("paid", True)
    with cast.staff("tax payer", TAX_OFFICER | {"tax.payment.read"}) as ctx:
        paid = ctx.db.scalars(select(TaxPayment)).one()
        assert (paid.reference, paid.tax_amount) == (number, Decimal("4.50"))


def _payroll(cast: Cast, held: Held, key: str, first: date) -> None:
    """One person's salary with its three deductions, approved and posted."""
    person = cast.person("newcomer")
    officer = PAY_OFFICER
    with cast.staff("pay officer", officer) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": first.isoformat(),
            },
        )
    with cast.staff("pay officer", officer) as ctx:
        parts = [
            service.create_pay_component(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=PayComponentInput(
                    component_code=code,
                    name=code,
                    kind=sort,
                    expense_account_ref=expense,
                    liability_account_ref=owed,
                    liability_destination_ref=receiver,
                ),
            )
            for code, sort, expense, owed, receiver in (
                ("BASIC", "earning", _ACCOUNTS["salaries"][0], None, None),
                *(
                    (name, "deduction", None, account, receiver)
                    for name, _, account, receiver in DEDUCTIONS
                ),
            )
        ]
        structure = service.create_pay_structure(
            ctx.db,
            tenant_id=ctx.tenant_id,
            code="STAFF",
            name="Staff",
            currency=Currency("NGN", 2),
        )
        pay_structure.publish(
            ctx,
            structure.id,
            first,
            _ACCOUNTS["salaries_owed"][0],
            tuple(part.id for part in parts),
        )
    for code, amount in (("BASIC", PAY), *((x[0], x[1]) for x in DEDUCTIONS)):
        with cast.staff("pay officer", officer) as ctx:
            make(
                ctx,
                held,
                f"{key}:agreement:{code}",
                f"agreement:{code}",
                "pay_agreement",
                given={
                    "paid_person": str(person),
                    "pay_component": code,
                    "amount": str(amount),
                    "from_day": first.isoformat(),
                },
            )
    with cast.staff("pay officer", officer) as ctx:
        pay_structure.assign(ctx, person, first)
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "payroll_run",
            given={
                "run_name": f"Salaries {held.run[:8]}",
                "first_day_paid": first.isoformat(),
                "last_day_paid": _last_day(first).isoformat(),
                "pay_currency": "NGN",
            },
        )
    for step in ("approve", "post"):
        with cast.staff("pay officer", officer) as ctx:
            carry_out(
                ctx,
                kind("payroll_run").model,
                step,
                UUID(held.ids["run"]),
                key=f"{key}:{step}",
            )


def _return_filed(
    cast: Cast,
    held: Held,
    key: str,
    definition: UUID,
    first: date,
    end: date,
) -> None:
    """This month's return, prepared and filed; the clock is planted a month on."""
    with cast.staff("setup", SETUP) as ctx:
        period = tax_service.create_filing_obligation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition_id=definition,
            obligation_ref=f"P-{held.run[:8]}",
            period_start=first,
            period_end=end,
            due_on=end + timedelta(days=21),
            taxpayer_ref="made-up",
        ).id
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        with planted(returns, "date", _NextMonth):
            returns.make_return(ctx, period, {})
    for action in ("prepare", "file"):
        with cast.staff("tax officer", TAX_OFFICER) as ctx:
            made = ctx.db.scalars(
                select(TaxReturn).where(TaxReturn.obligation_id == period)
            ).one()
            filed = {"filing_reference": f"walk-{held.run[:8]}"}
            carry_out(
                ctx,
                TaxReturn,
                action,
                made.id,
                key=f"{key}:{action}",
                values=filed if action == "file" else None,
            )


def _tax_posting_rules(cast: Cast, held: Held, key: str) -> None:
    """Which account a filed return's tax is paid off."""
    with cast.staff("setup", SETUP) as ctx:
        owed = str(_account(ctx, held, "tax_due", "2340", "owed"))
        catalogues = RoleCatalogueRegistry()
        catalogues.register(RoleCatalogue.from_data(catalogue_data()))
        save_posting_rules(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SavePostingRules(
                "tax",
                {TAX_OWED: {RETURN_KEY: {"*": owed}}},
                "scenario",
                ctx.actor_id,
            ),
            catalogues=catalogues,
            tax_keys=_NoTaxKeys(),
            idempotency_key=f"{key}:tax-rules",
            idempotency_expires_at=None,
        )
