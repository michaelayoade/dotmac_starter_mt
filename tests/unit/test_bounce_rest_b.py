"""The architect's points on the bounce, and cases for a payment in doubt.

Written, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from dotmac_billing import money_back
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.models import TENANT_TABLES
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging, jobs, provider_money
from dotmac_money_flows.contracts import RatedChargeKeyV1
from dotmac_money_flows.funded_charge import charge_ref_for
from dotmac_payments import provider

from tests.unit.test_payment_outcome_unknown import _unknown
from tests.unit.test_payments_provider_answers import SCOPE, _ask, db  # noqa: F401

NOW = datetime(2026, 4, 20, tzinfo=UTC)


def test_bounced_money_is_a_money_table() -> None:
    assert "bounced_money" in TENANT_TABLES


@pytest.mark.parametrize(
    ("evidence", "why", "refused"),
    [
        ("recorded_by_hand", "", True),
        ("imported_file", "", True),
        ("MANUAL", "", True),
        ("recorded_by_hand", "at the counter", False),
        ("provider_api", "", False),
    ],
)
def test_every_typed_road_is_asked(monkeypatch, evidence, why, refused) -> None:
    monkeypatch.setattr(
        money_back,
        "needs_reason_after_bounce",
        stand_in(money_back.needs_reason_after_bounce, lambda *a: True),
    )
    command = SimpleNamespace(
        confirmation_evidence=evidence,
        why_after_bounce=why,
        billing_account_id=uuid4(),
        observed_at=NOW,
        source_system="s",
        source_settlement_key="k",
    )
    session = SimpleNamespace(scalar=lambda statement: None)
    if refused:
        with pytest.raises(BillingRuleViolation):
            money_back.refuse_without_reason_after_bounce(session, uuid4(), command)
    else:
        money_back.refuse_without_reason_after_bounce(session, uuid4(), command)


def test_only_a_charge_for_the_same_thing_is_told_of() -> None:
    bounce = SimpleNamespace(charges=(("subs", "line", "a1"),))
    again = charge_ref_for(RatedChargeKeyV1("subs", "line", "a1", "2"))
    other = charge_ref_for(RatedChargeKeyV1("subs", "line", "a10", "1"))
    assert jobs._same_thing(bounce, [again])
    assert not jobs._same_thing(bounce, [other])
    assert not jobs._same_thing(SimpleNamespace(charges=()), [again])


def test_a_payment_in_doubt_counts_as_coming(db) -> None:  # noqa: F811
    _ask(db, "a1")
    _unknown(db)
    assert provider.provider_has_payment(
        db,
        scope=SCOPE,
        target_references=("invoice:1",),
        stands=timedelta(days=3650),
    )
    assert provider.waiting_money(db, scope=SCOPE, payer_references=("account:1",))


@pytest.mark.parametrize("state", ["paid", "under_way"])
def test_not_taken_is_refused_where_the_provider_has_it(monkeypatch, state) -> None:
    monkeypatch.setattr(
        provider_money, "_may", stand_in(provider_money._may, lambda *a: None)
    )
    monkeypatch.setattr(
        provider_money,
        "open_report",
        stand_in(
            provider_money.open_report,
            lambda *a, **k: SimpleNamespace(kind="not_known", external_reference="a1"),
        ),
    )
    monkeypatch.setattr(
        provider_money,
        "close_provider_report",
        stand_in(provider_money.close_provider_report, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        provider_money,
        "provider_ask",
        stand_in(
            provider_money.provider_ask,
            lambda *a, **k: SimpleNamespace(provider_state=state),
        ),
    )
    ctx = SimpleNamespace(db=MagicMock(), tenant_id=uuid4(), actor_id=uuid4())
    with pytest.raises(provider_money.MoneyRefused):
        provider_money.Ledger().not_taken(ctx, uuid4(), "why")


def test_used_days_of_an_ended_service_go_by_the_invoice(monkeypatch) -> None:
    change = SimpleNamespace(
        used_unpaid=SimpleNamespace(is_positive=True),
        billing_account_id=uuid4(),
        recorded_at=NOW,
        period_starts_at=NOW - timedelta(days=9),
        source_system="s",
        source_kind="k",
        source_fact_id="f",
        source_fact_version="1",
        contract_line_ref="c",
        contract_version="1",
        price_version_id="p",
    )
    given: dict = {}
    monkeypatch.setattr(
        charging,
        "get_paid_time_changes",
        stand_in(charging.get_paid_time_changes, lambda *a, **k: [change]),
    )
    monkeypatch.setattr(
        charging, "_source", lambda key: SimpleNamespace(read=lambda *a: None)
    )
    monkeypatch.setattr(
        charging,
        "_billed",
        stand_in(charging._billed, lambda *a: SimpleNamespace(obligation_id=uuid4())),
    )
    monkeypatch.setattr(
        charging,
        "get_charge_tax_terms",
        stand_in(
            charging.get_charge_tax_terms,
            lambda *a, **k: ("category:internet:from:2026-01-01", True),
        ),
    )
    monkeypatch.setattr(charging, "ChargeV1", lambda **kw: given.update(kw))
    key = RatedChargeKeyV1("money_flows", "used_days", str(uuid4()), "1")
    charging._used_days(None, uuid4(), key)
    assert (given["tax_category"], given["price_includes_tax"]) == ("internet", True)


@pytest.mark.parametrize(("went", "said"), [(True, True), (False, False)])
def test_the_answer_says_the_money_went_back(monkeypatch, went, said) -> None:
    billed = SimpleNamespace(
        invoice_id=uuid4(),
        credited_in_full=True,
        money_went_back=went,
        period_starts_at=None,
        period_ends_at=None,
        invoice_number="INV-1",
        contract_version="1",
        credited_by=None,
        credited_why=None,
        credited_at=None,
        amount=Decimal(0),
    )
    monkeypatch.setattr(
        charging, "_find", stand_in(charging._find, lambda *a, **k: None)
    )
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: billed)
    )
    key = RatedChargeKeyV1("s", "k", "f", "1")
    answer = charging._taken(None, uuid4(), key)
    assert answer is not None and answer.money_went_back is said
