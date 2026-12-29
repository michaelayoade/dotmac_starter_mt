"""The sixth architect's amounts for X1 to X4, X6 and X7, and the refusal of
"Charge services". All figures are made up.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_billing import models as billing
from dotmac_billing import money_back
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging, charging_switch
from dotmac_subscriptions import charges, stop_warnings
from dotmac_subscriptions.models import SubscriptionLineCharge
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm
from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
NGN = currency("NGN")


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


def _ngn(amount: str) -> Money:
    return Money.of(Decimal(amount), NGN)


def _sqlite(*models):
    schemas = {model.__table__.schema for model in models}
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": dict.fromkeys(schemas)},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    for model in models:
        model.__table__.create(engine)
    return engine


def _row(model, **values):
    """An insert with every other required column filled with something."""
    fill = {
        str: "x",
        int: 1,
        Decimal: Decimal(0),
        datetime: _at(4),
        date: date(2026, 4, 1),
        bool: False,
    }
    for column in model.__table__.columns:
        if column.name in values or column.nullable or column.server_default:
            continue
        if column.default is None:
            kind = column.type.python_type
            values[column.name] = uuid.uuid4() if kind is uuid.UUID else fill[kind]
    return insert(model).values(**values)


def test_x1_a_plan_change_is_not_the_next_period() -> None:
    """April, 10,000 paid; upgraded on the 16th (3,000); the 10,000 bounces on
    the 25th: 24 days are used, 8,000, not the 15 days before the upgrade."""
    engine = _sqlite(
        billing.RatedObligation, billing.DocumentLine, billing.DocumentEvent
    )
    account, line_ref = uuid.uuid4(), str(uuid.uuid4())
    invoices = (uuid.uuid4(), uuid.uuid4())
    with Session(engine) as db:
        for invoice, starts, fact in zip(
            invoices, (_at(4), _at(4, 16)), (line_ref, str(uuid.uuid4())), strict=True
        ):
            charge = uuid.uuid4()
            db.execute(
                _row(
                    billing.RatedObligation,
                    id=charge,
                    tenant_id=TENANT,
                    billing_account_id=account,
                    contract_line_ref=line_ref,
                    source_fact_id=fact,
                    natural_key_digest=str(charge),
                    period_start=starts,
                    period_end=_at(5),
                )
            )
            write_past_the_orm(
                db,
                _row(
                    billing.DocumentLine,
                    tenant_id=TENANT,
                    billing_account_id=account,
                    document_id=invoice,
                    obligation_id=charge,
                ),
            )
        april = SimpleNamespace(id=invoices[0], billing_account_id=account)
        stop = money_back._next_began(db, TENANT, april, _at(4), _at(4, 25))
    assert stop.day == 25
    _until, used = money_back.paid_time(
        total=Decimal(10000),
        still_paid=Decimal(0),
        starts_at=_at(4),
        ends_at=_at(5),
        at=_at(4, 25),
        zone="UTC",
        minor_units=2,
    )
    assert used == Decimal(8000)


def test_x2_the_other_service_that_lost_the_same_money_is_counted(
    monkeypatch,
) -> None:
    """20,000 paid A and B and bounces; 10,000 comes in: it is not there for A
    alone, because B needs 10,000 of it too."""
    other = SimpleNamespace(
        contract_line_key=uuid.uuid4(), contract_id=TENANT, free=False, moved_days=0
    )
    asked: dict = {}
    db = SimpleNamespace(scalars=lambda *a: SimpleNamespace(all=lambda: [other]))
    patch_charges(monkeypatch, "_setting", lambda *a: 3)
    patch_charges(monkeypatch, "never_stopped_for_money", lambda *a: False)
    patch_charges(monkeypatch, "_row_key", lambda row: row.contract_line_key)
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(state="taken_back", ends_at=None),
    )
    patch_charges(monkeypatch, "covers_again", lambda *a, **k: asked.update(k) or False)
    contract = SimpleNamespace(billing_account_id=TENANT)
    row = SimpleNamespace(contract_line_key=uuid.uuid4())
    charges.money_is_there(db, TENANT, contract, row, _at(4, 20), None)
    assert asked["beside"] == [other.contract_line_key]


def _billed(total: str, ends: datetime, original: datetime = _at(5)):
    return SimpleNamespace(
        invoice_id=uuid.uuid4(),
        voided=False,
        credited_in_full=False,
        period_starts_at=_at(4),
        period_ends_at=ends,
        original_ends_at=original,
        total_amount=_ngn(total),
    )


def _credits(monkeypatch, billed: dict) -> list:
    given: list = []
    monkeypatch.setattr(charging, "_billed", lambda db, scope, key: billed[key])
    monkeypatch.setattr(charging, "company_day", lambda db, t, m: m.date())
    monkeypatch.setattr(charging, "charge_ref_for", lambda key: str(key))
    monkeypatch.setattr(
        charging,
        "run_billing",
        stand_in(
            charging.run_billing,
            lambda db, scope, right, command, **k: given.append(command.total),
        ),
    )
    return given


CTX = SimpleNamespace(db=None, tenant_id=TENANT, actor_id=TENANT, now=_at(4, 11))


def test_x3_a_one_time_price_partly_paid_back_gives_the_rest(monkeypatch) -> None:
    """20,000, 4,000 bounced: 16,000 goes back, not 12,800."""
    given = _credits(monkeypatch, {"setup": _billed("20000.00", _at(4, 25))})
    charging.credit_unused(
        CTX,
        "setup",
        _at(4),
        "never delivered",
        share=Decimal("0.8"),
        of_original=True,
    )
    assert given == [_ngn("16000.00")]


def test_x3_a_plan_difference_partly_paid_back(monkeypatch) -> None:
    """3,000 for April, 1,000 bounced and asked again for the month; ended on
    the 11th: 2,000 goes back (1,333.33 and 666.67), not 1,667."""
    given = _credits(
        monkeypatch,
        {
            "first": _billed("3000.00", _at(4, 21)),
            "again": _billed("1000.00", _at(5)),
        },
    )
    parts = [
        charges._Part("first", Decimal(2000), Decimal(2000), 0, full=Decimal(3000)),
        charges._Part("again", Decimal(1000), Decimal(1000), 0, full=Decimal(1000)),
    ]
    for part in parts:
        charges.give_back(CTX, part, part.left, _at(4, 11), "ended", moved=0)
    assert given == [_ngn("1333.33"), _ngn("666.67")]


def test_a_plan_difference_partly_bounced_goes_back_once(monkeypatch) -> None:
    """D-705, through ``paid_parts``: 3,000 for April, 2,000 bounced and asked
    again; ended on the 11th. 2,000 goes back (666.67 and 1,333.33)."""
    change = SimpleNamespace(
        id=uuid.uuid4(),
        state="applied",
        old_price=Decimal(10000),
        new_price=Decimal(13000),
        credited=False,
        days_moved=0,
        period_starts_at=_at(4),
        period_ends_at=_at(5),
        asked_again=["2000.00"],
        asked_spans=[["2000.00", _at(4).isoformat(), _at(5).isoformat()]],
        closed=False,
    )
    patch_charges(monkeypatch, "change_charge", lambda *a: None)
    patch_charges(monkeypatch, "company_day", lambda db, t, m: m.date())
    # 2,000 of the first invoice went back
    patch_charges(
        monkeypatch,
        "charge_state",
        lambda db, t, key: (
            SimpleNamespace(state="invoiced", went_back=_ngn("2000.00"))
            if key == charges._key(change.id, 0, 0)
            else None
        ),
    )
    db = SimpleNamespace(scalars=lambda *a: SimpleNamespace(all=lambda: [change]))
    row = SimpleNamespace(contract_line_key=uuid.uuid4(), number=1, again=0, free=False)
    given = _credits(
        monkeypatch,
        {
            charges._key(change.id, 0, 0): _billed("3000.00", _at(4, 11)),
            charges._key(change.id, 0, 1): _billed("2000.00", _at(5)),
        },
    )
    for part in charges.paid_parts(db, TENANT, row)[1:]:  # without the period
        charges.give_back(CTX, part, part.left, _at(4, 11), "ended", moved=0)
    assert given == [_ngn("666.67"), _ngn("1333.33")]


def test_x4_an_older_bounced_period_is_no_longer_to_decide() -> None:
    engine = _sqlite(SubscriptionLineCharge)
    paid_later, still_waiting = uuid.uuid4(), uuid.uuid4()
    with Session(engine) as db:
        for line, number in ((paid_later, 1), (paid_later, 2), (still_waiting, 1)):
            db.execute(
                _row(
                    SubscriptionLineCharge,
                    tenant_id=TENANT,
                    contract_line_key=line,
                    number=number,
                )
            )
        found = db.execute(
            select(
                SubscriptionLineCharge.contract_line_key, SubscriptionLineCharge.number
            ).where(charges.newest_of_its_line())
        ).all()
    assert sorted((str(line), n) for line, n in found) == sorted(
        [(str(paid_later), 2), (str(still_waiting), 1)]
    )


@pytest.mark.parametrize(("after", "refused"), [(True, False), (False, True)])
def test_x6_a_missing_message_matters_only_where_somebody_pays_ahead(
    monkeypatch, after, refused
) -> None:
    db = SimpleNamespace(scalars=lambda *a: SimpleNamespace(all=lambda: [TENANT]))
    monkeypatch.setattr(
        stop_warnings,
        "stops_apply",
        stand_in(stop_warnings.stops_apply, lambda *a: True),
    )
    monkeypatch.setattr(
        stop_warnings,
        "needs_period",
        stand_in(stop_warnings.needs_period, lambda *a: after),
    )
    monkeypatch.setattr(
        stop_warnings,
        "cannot_send",
        stand_in(stop_warnings.cannot_send, lambda *a: "it has no sender"),
    )
    why = stop_warnings.STOP_MESSAGE_CAN_GO.why_not(db, TENANT)
    assert (why is not None) is refused


def test_x7_a_change_is_cut_where_the_money_still_paid_ends(monkeypatch) -> None:
    """Paid until the 25th of April, days settled to the 16th: cut on the 25th."""
    under = SimpleNamespace(number=1, moved_days=0)
    patch_charges(monkeypatch, "_asked", lambda *a: [under])
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(
            bounced_at=_at(4, 16), settled_until=_at(4, 16), ends_at=_at(4, 25)
        ),
    )
    contract = SimpleNamespace(status="active", ended_on=None)
    change = SimpleNamespace(contract_line_key=uuid.uuid4(), paid_number=1)
    assert charges._cut_to(None, TENANT, contract, change, _at(5)) == _at(4, 25)


def test_charge_services_cannot_be_on_yet(monkeypatch) -> None:
    """A switch already saved as on charges nothing, and no new one goes on."""
    day = _at(4).date()
    db = SimpleNamespace(scalar=lambda *a: day)
    assert charging_switch.may_charge(db, TENANT, day + timedelta(days=1)) is False
    monkeypatch.setattr(charging_switch, "object_session", lambda record: db)
    with pytest.raises(ConflictError, match="Charging can't be switched on yet"):
        charging_switch.only_one(None, SimpleNamespace(tenant_id=TENANT), None, day)
    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases
    row = SimpleNamespace(from_day=day, database_mark="here")
    monkeypatch.setattr(
        charging_switch,
        "_switched_on",
        stand_in(charging_switch._switched_on, lambda *a: row),
    )
    monkeypatch.setattr(
        charging_switch, "why_shut", stand_in(charging_switch.why_shut, lambda *a: None)
    )
    assert charging_switch.may_charge(db, TENANT, day) is True


@pytest.mark.parametrize(
    ("asked", "went", "standing"),
    [
        # bounced whole and never asked again: nothing stands
        ([], {0: "3000.00"}, ["0"]),
        # asked again, bounced again and not asked a second time
        (["3000.00"], {0: "3000.00", 1: "3000.00"}, ["0", "0"]),
        (["2000.00"], {0: "2000.00", 1: "500.00"}, ["1000", "1500"]),
    ],
)
def test_each_invoice_of_a_difference_is_counted_from_its_own_total(
    monkeypatch, asked, went, standing
) -> None:
    """D-725: 3,000 for April."""
    change = SimpleNamespace(
        id=uuid.uuid4(),
        period_starts_at=_at(4),
        period_ends_at=_at(5),
        asked_again=asked,
        asked_spans=[[a, _at(4).isoformat(), _at(5).isoformat()] for a in asked],
    )
    states = {
        charges._key(change.id, 0, n): SimpleNamespace(
            state="invoiced", went_back=_ngn(amount)
        )
        for n, amount in went.items()
    }
    patch_charges(monkeypatch, "change_charge", lambda *a: None)
    patch_charges(monkeypatch, "company_day", lambda db, t, m: m.date())
    patch_charges(monkeypatch, "charge_state", lambda db, t, key: states.get(key))
    found = charges._live_rates(None, TENANT, change, Decimal("3000.00"))
    assert found == [Decimal(x) for x in standing]
