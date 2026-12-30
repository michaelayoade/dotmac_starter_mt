"""Unit proofs for GAP-3 ``apply_balance_on_invoice_issued``: gates and ordering.

No database: the Billing owner calls are replaced by recording fakes at the
module seam, so each gate, the lock order, the source reference and the dating
rule are exercised in isolation. ``db`` is a bare object: any write or event
through it would fail the test.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_billing import BillingRuleViolation, OpenReceivableDocumentV1
from dotmac_billing.contracts import DueDateBasisStatus
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import (
    BalancePassFailed,
    DepositApplication,
    InvoiceIssuedV1,
    SettlePolicyV1,
    SettlePorts,
    apply_balance_on_invoice_issued,
)
from dotmac_money_flows import _credit_dating as dating
from dotmac_money_flows import settle as flows

NOW = datetime(2026, 11, 1, tzinfo=UTC)
NGN = Currency("NGN", 2)
ACCOUNT = uuid4()
SCOPE = TenantScope(uuid4())


@pytest.fixture(autouse=True)
def _nothing_waits_to_be_credited(monkeypatch):
    """What is still to pay is what is open, unless a case says otherwise."""
    monkeypatch.setattr(
        flows,
        "still_to_pay",
        lambda db, *, scope, document_id: (
            flows.get_document_exposure(
                db, scope=scope, document_id=document_id
            ).collectible_receivable
        ),
    )


def _money(amount: str) -> Money:
    return Money.of(amount, NGN)


def _doc(doc_id, amount, *, issued=0, due=0, version=1):
    return OpenReceivableDocumentV1(
        document_id=doc_id,
        issued_at=NOW + timedelta(days=issued),
        due_at=NOW + timedelta(days=due),
        collectible_receivable=_money(amount),
        service_ref=None,
        source_version=version,
        financial_state="open",
        due_at_basis=DueDateBasisStatus.VERIFIED,
    )


class _World:
    """Records every owner call the command makes, in order."""

    def __init__(self, monkeypatch, *, documents, trigger, **kw):
        self.calls: list[str] = []
        self.paid: list[SimpleNamespace] = []
        self.terms_at: list[datetime] = []
        self.policy = kw.get("policy", SettlePolicyV1(version="p"))
        self.balance = kw.get("balance", "500.00")
        self.contract = kw.get("contract", "postpaid")
        self.outstanding = kw.get("outstanding", "100.00")
        self.walk = documents
        self.refuse = kw.get("refuse", {})
        self.fail_with = kw.get("fail_with")
        self.trigger = trigger
        self.cash = kw.get("cash", [])  # (kind, credit amount, days after NOW)
        self.statements: list[SimpleNamespace] = []
        self.cap = kw.get("cap")  # Billing's statement size cap, when under test
        # from when the company has had default terms
        self.terms_from = kw.get("terms_from", NOW - timedelta(days=3650))
        self.own_terms = kw.get("own_terms", False)  # the account says all

        def exposure(db, *, scope, document_id):
            self.calls.append("exposure")
            return SimpleNamespace(
                billing_account_id=ACCOUNT,
                collectible_receivable=_money(self.outstanding),
            )

        def availability(db, *, scope, request):
            self.calls.append("lock")
            assert request.billing_account_id == ACCOUNT
            return SimpleNamespace(unrestricted=_money(self.balance))

        def listing(db, scope, account_id, currency):
            self.calls.append("walk")
            return self.walk

        def statement(db, *, scope, request):
            self.calls.append("statement")
            self.statements.append(request)
            lines = [
                SimpleNamespace(
                    group_kind=kind,
                    occurred_at=NOW + timedelta(days=days),
                    delta=SimpleNamespace(available_credit=_money(amount)),
                )
                for kind, amount, days in self.cash
            ]
            lines = [
                line
                for line in lines
                if request.occurred_from <= line.occurred_at < request.occurred_to
            ]
            if self.cap is not None and len(lines) > self.cap:
                raise BillingRuleViolation("statement_too_large", "too large")
            return SimpleNamespace(lines=lines)

        def terms(db, *, scope, account_id, at):
            self.calls.append("terms")
            self.terms_at.append(at)
            if self.terms_from is None and not self.own_terms:
                raise BillingRuleViolation("terms_default_missing", "none")
            return SimpleNamespace(contract_type=SimpleNamespace(value=self.contract))

        def draw(db, *, scope, command):
            self.calls.append("draw")
            if self.fail_with is not None:
                raise self.fail_with
            code = self.refuse.get(command.document_id)
            if code is not None:
                raise BillingRuleViolation(code, "refused")
            self.paid.append(command)

        def no_event(*a, **k):
            raise AssertionError("GAP-3 emits no event")

        monkeypatch.setattr(flows, "get_document_exposure", exposure)
        monkeypatch.setattr(flows, "get_funding_availability", availability)
        monkeypatch.setattr(flows, "_walk_open_documents", listing)
        monkeypatch.setattr(flows, "get_effective_account_terms", terms)
        monkeypatch.setattr(
            flows, "first_default_terms_from", lambda db, *, scope: self.terms_from
        )
        monkeypatch.setattr(dating, "get_account_statement", statement)

        def billing(db, scope, name, command, **kwargs):
            assert name == "billing.payment.spread"
            draw(db, scope=scope, command=command)
            return uuid4()

        monkeypatch.setattr(flows, "run_billing", billing)
        monkeypatch.setattr(
            flows, "enqueue_event", stand_in(flows.enqueue_event, no_event)
        )

    def run(self):
        reader = SimpleNamespace(read=lambda db, *, scope: self.policy)
        ports = SettlePorts(targets=SimpleNamespace(), policy=reader)
        return apply_balance_on_invoice_issued(
            object(),
            scope=SCOPE,
            request=InvoiceIssuedV1(self.trigger),
            ports=ports,
        )


def test_the_account_lock_is_taken_first_then_the_gates_are_read(monkeypatch):
    new = uuid4()
    world = _World(monkeypatch, trigger=new, documents=[_doc(new, "100.00")])
    outcome = world.run()
    assert world.calls[:2] == ["exposure", "lock"]
    assert world.calls.index("lock") < world.calls.index("terms")
    assert outcome.applied_document_ids == (new,)
    assert outcome.reason_code is None
    assert outcome.billing_account_id == ACCOUNT


def test_policy_none_is_a_quiet_no_op(monkeypatch):
    new = uuid4()
    policy = SettlePolicyV1(version="p", deposit_application=DepositApplication.NONE)
    world = _World(
        monkeypatch, trigger=new, documents=[_doc(new, "100.00")], policy=policy
    )
    outcome = world.run()
    assert outcome.reason_code == "deposit_application_off"
    assert outcome.applied_document_ids == ()
    assert "draw" not in world.calls and "walk" not in world.calls
    assert "statement" not in world.calls


def test_a_new_invoice_that_is_no_longer_open_is_a_no_op(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch, trigger=new, documents=[_doc(new, "100.00")], outstanding="0.00"
    )
    assert world.run().reason_code == "invoice_not_open"
    assert "draw" not in world.calls
    assert "statement" not in world.calls


def test_a_positive_invoice_missing_from_the_open_list_is_a_fault_not_a_no_op(
    monkeypatch,
):
    new = uuid4()
    world = _World(monkeypatch, trigger=new, documents=[_doc(uuid4(), "10.00")])
    with pytest.raises(BalancePassFailed) as caught:
        world.run()
    assert caught.value.code == "invoice_missing_from_open_documents"
    assert "draw" not in world.calls


def test_no_balance_exits_before_any_document_walk(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch, trigger=new, documents=[_doc(new, "100.00")], balance="0.00"
    )
    assert world.run().reason_code == "no_balance"
    assert "walk" not in world.calls and "draw" not in world.calls
    assert "statement" not in world.calls


def test_a_prepaid_account_is_a_no_op_even_with_balance_and_an_open_invoice(
    monkeypatch,
):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "100.00")],
        contract="prepaid",
    )
    outcome = world.run()
    assert outcome.reason_code == "account_not_postpaid"
    assert outcome.applied_document_ids == ()
    assert "draw" not in world.calls
    assert "statement" not in world.calls


def test_the_terms_are_read_at_the_new_invoices_issue_date(monkeypatch):
    new = uuid4()
    world = _World(monkeypatch, trigger=new, documents=[_doc(new, "100.00", issued=3)])
    world.run()
    assert world.terms_at == [NOW + timedelta(days=3)]


def test_the_pass_pays_oldest_due_first_with_deterministic_source_refs(monkeypatch):
    new, older = uuid4(), uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        balance="500.00",
        documents=[
            _doc(new, "100.00", issued=10, due=40),
            _doc(older, "80.00", issued=1, due=5),
        ],
    )
    outcome = world.run()
    assert outcome.applied_document_ids == (older, new)
    assert [c.source_ref for c in world.paid] == [
        f"money-flows:settle:issue:{new}:{older}:1",
        f"money-flows:settle:issue:{new}:{new}:1",
    ]
    assert [c.amount for c in world.paid] == [_money("80.00"), _money("100.00")]


def test_a_replay_derives_the_same_source_references(monkeypatch):
    new = uuid4()
    docs = [_doc(new, "100.00")]
    first = _World(monkeypatch, trigger=new, documents=docs)
    first.run()
    second = _World(monkeypatch, trigger=new, documents=docs)
    second.run()
    assert [c.source_ref for c in first.paid] == [c.source_ref for c in second.paid]


def test_the_application_date_is_the_later_of_the_two_issue_dates(monkeypatch):
    new, older, newer = uuid4(), uuid4(), uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[
            _doc(older, "10.00", issued=1, due=1),
            _doc(new, "10.00", issued=5, due=2),
            _doc(newer, "10.00", issued=9, due=3),
        ],
    )
    world.run()
    dates = {c.document_id: c.occurred_at for c in world.paid}
    assert dates[older] == NOW + timedelta(days=5)  # never before the new invoice
    assert dates[new] == NOW + timedelta(days=5)
    assert dates[newer] == NOW + timedelta(days=9)  # never before the paid invoice


def test_a_misfit_is_skipped_and_a_smaller_invoice_is_still_paid(monkeypatch):
    new, big = uuid4(), uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(big, "900.00", due=1), _doc(new, "50.00", due=2)],
        refuse={big: "credit_insufficient_backing"},
    )
    outcome = world.run()
    assert outcome.applied_document_ids == (new,)


def test_when_nothing_fits_the_outcome_says_so_and_posts_nothing(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "900.00")],
        refuse={new: "credit_exceeds_non_withholding_room"},
    )
    outcome = world.run()
    assert outcome.applied_document_ids == ()
    assert outcome.reason_code == "no_invoice_fits"
    assert world.paid == []


def test_any_other_owner_refusal_raises_and_nothing_is_swallowed(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "100.00")],
        fail_with=BillingRuleViolation("account_held", "held"),
    )
    with pytest.raises(BillingRuleViolation):
        world.run()


def test_an_unreadable_open_document_list_raises_rather_than_staying_quiet(
    monkeypatch,
):
    new = uuid4()
    world = _World(monkeypatch, trigger=new, documents=None)
    with pytest.raises(BalancePassFailed) as caught:
        world.run()
    assert caught.value.code == "open_documents_unreadable"
    assert "draw" not in world.calls


def test_a_document_of_another_account_is_refused(monkeypatch):
    new = uuid4()
    world = _World(monkeypatch, trigger=new, documents=[_doc(new, "1.00")])
    calls = iter([ACCOUNT, uuid4()])

    def exposure(db, *, scope, document_id):
        return SimpleNamespace(
            billing_account_id=next(calls), collectible_receivable=_money("1.00")
        )

    monkeypatch.setattr(flows, "get_document_exposure", exposure)
    with pytest.raises(BalancePassFailed) as caught:
        world.run()
    assert caught.value.code == "document_account_mismatch"


def test_the_trigger_is_only_a_document_id():
    assert InvoiceIssuedV1(UUID(int=1)).document_id == UUID(int=1)


def test_the_source_reference_carries_the_documents_source_version(monkeypatch):
    new = uuid4()
    first = _World(monkeypatch, trigger=new, documents=[_doc(new, "10.00", version=3)])
    first.run()
    second = _World(monkeypatch, trigger=new, documents=[_doc(new, "10.00", version=7)])
    second.run()
    assert first.paid[0].source_ref.endswith(f"{new}:{new}:3")
    assert second.paid[0].source_ref.endswith(f"{new}:{new}:7")
    assert first.paid[0].source_ref != second.paid[0].source_ref


def test_the_statement_is_read_from_the_earliest_base_to_a_far_bound(monkeypatch):
    new, older = uuid4(), uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(older, "10.00", issued=1), _doc(new, "10.00", issued=5)],
    )
    world.run()
    (request,) = world.statements
    assert request.occurred_from == NOW + timedelta(days=5)  # max(trigger, doc)
    assert request.occurred_to == datetime(9999, 12, 31, tzinfo=UTC)
    assert request.billing_account_id == ACCOUNT
    assert request.currency == NGN
    assert world.calls.index("lock") < world.calls.index("statement")


def test_cash_received_after_the_invoice_dates_moves_the_application_date(
    monkeypatch,
):
    new, older = uuid4(), uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(older, "10.00", issued=1), _doc(new, "10.00", issued=5)],
        cash=[("settlement_accepted", "50.00", 7), ("settlement_accepted", "5.00", 6)],
    )
    world.run()
    assert {c.occurred_at for c in world.paid} == {NOW + timedelta(days=7)}


def test_cash_older_than_the_invoice_dates_never_pulls_the_date_back(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "10.00", issued=5)],
        cash=[("settlement_accepted", "50.00", 2)],
    )
    world.run()
    assert world.paid[0].occurred_at == NOW + timedelta(days=5)


def test_only_accepted_cash_that_adds_credit_counts(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "10.00", issued=5)],
        cash=[
            ("allocation", "50.00", 9),  # not a cash acceptance
            ("settlement_accepted", "0.00", 8),  # adds no credit
        ],
    )
    world.run()
    assert world.paid[0].occurred_at == NOW + timedelta(days=5)


def test_a_statement_failure_propagates_and_posts_nothing(monkeypatch):
    new = uuid4()
    world = _World(monkeypatch, trigger=new, documents=[_doc(new, "10.00")])

    def boom(db, *, scope, request):
        raise BillingRuleViolation("statement_integrity", "bad ledger")

    monkeypatch.setattr(dating, "get_account_statement", boom)
    with pytest.raises(BillingRuleViolation):
        world.run()
    assert world.paid == []


def _paid_date(world):
    world.run()
    return world.paid[0].occurred_at


def test_an_overflowing_statement_is_split_and_the_newer_half_wins(monkeypatch):
    new = uuid4()
    far = 2_700_000  # lands in the newer half of the first split
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "10.00", issued=5)],
        cap=2,
        cash=[
            ("settlement_accepted", "5.00", 7),
            ("allocation", "1.00", 8),
            ("settlement_accepted", "9.00", far),
        ],
    )
    assert _paid_date(world) == NOW + timedelta(days=far)
    full, newer = world.statements
    assert newer.occurred_to == full.occurred_to  # newer half = [middle, end)
    assert (
        newer.occurred_from
        == full.occurred_from + (full.occurred_to - full.occurred_from) / 2
    )
    assert len(world.statements) == 2  # the newer half answered; older never read


def test_the_older_half_is_searched_when_the_newer_half_holds_no_cash(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "10.00", issued=5)],
        cap=2,
        cash=[
            ("settlement_accepted", "5.00", 7),
            ("settlement_accepted", "5.00", 9),
            ("allocation", "1.00", 11),
        ],
    )
    assert _paid_date(world) == NOW + timedelta(days=9)  # newest of the older half
    full, newer, older = world.statements[:3]
    assert newer.occurred_from == older.occurred_to  # the same midpoint
    assert older.occurred_from == full.occurred_from
    assert len(world.statements) < 200  # bounded


def test_no_cash_anywhere_leaves_the_base_date(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "10.00", issued=5)],
        cap=1,
        cash=[("allocation", "1.00", 7), ("allocation", "1.00", 9)],
    )
    assert _paid_date(world) == NOW + timedelta(days=5)


def test_a_window_that_cannot_be_split_raises_and_posts_nothing(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "10.00", issued=5)],
        cap=1,
        cash=[("settlement_accepted", "5.00", 7)] * 2,  # one instant, over the cap
    )
    with pytest.raises(BalancePassFailed) as caught:
        world.run()
    assert caught.value.code == "statement_unsplittable"
    assert world.paid == []
    assert len(world.statements) < 200  # bounded by the timestamp resolution


def test_another_billing_refusal_on_the_statement_is_not_split(monkeypatch):
    new = uuid4()
    world = _World(monkeypatch, trigger=new, documents=[_doc(new, "10.00")])
    seen = []

    def refuse(db, *, scope, request):
        seen.append(request)
        raise BillingRuleViolation("invalid_window", "bad")

    monkeypatch.setattr(dating, "get_account_statement", refuse)
    with pytest.raises(BillingRuleViolation):
        world.run()
    assert len(seen) == 1


def test_a_named_invoice_with_part_waiting_is_paid_what_is_asked(monkeypatch):
    bound = uuid4()
    paid: list[tuple[object, object]] = []
    monkeypatch.setattr(
        flows,
        "get_document_exposure",
        stand_in(
            flows.get_document_exposure,
            lambda *a, **k: SimpleNamespace(
                billing_account_id=ACCOUNT, collectible_receivable=_money("100.00")
            ),
        ),
    )
    monkeypatch.setattr(
        flows,
        "still_to_pay",
        stand_in(flows.still_to_pay, lambda *a, **k: _money("80.00")),
    )
    plan = SimpleNamespace(
        policy=SettlePolicyV1(version="p", deposit_application=DepositApplication.NONE),
        target=SimpleNamespace(bound_document_id=bound),
        intent=SimpleNamespace(target_reference=None, requested=_money("80.00")),
        cash=SimpleNamespace(confirmed=_money("80.00")),
    )

    flows.apply_money(
        SimpleNamespace(
            db=object(),
            scope=SCOPE,
            command=None,
            plan=plan,
            account_id=ACCOUNT,
            settlement_id=uuid4(),
            pay_whole=lambda document, owed: paid.append((document, owed)),
        )
    )

    assert paid == [(bound, _money("80.00"))]


def test_an_invoice_older_than_the_first_terms_is_judged_by_those(monkeypatch):
    new = uuid4()
    first = NOW + timedelta(days=10)
    world = _World(
        monkeypatch, trigger=new, documents=[_doc(new, "100.00")], terms_from=first
    )
    assert world.run().applied_document_ids == (new,)
    assert world.terms_at == [first]


def test_with_no_default_terms_at_all_the_pass_says_so(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch, trigger=new, documents=[_doc(new, "100.00")], terms_from=None
    )
    assert world.run().reason_code == "terms_missing"
    assert "draw" not in world.calls


def test_an_account_with_its_own_terms_needs_no_default(monkeypatch):
    new = uuid4()
    world = _World(
        monkeypatch,
        trigger=new,
        documents=[_doc(new, "100.00")],
        terms_from=None,
        own_terms=True,
    )
    assert world.run().applied_document_ids == (new,)


def test_received_money_pays_nothing_until_it_is_switched_on(monkeypatch):
    monkeypatch.setattr(flows, "resolve", lambda db, spec, *, tenant_id: False)
    outcome = flows.apply_balance_on_money_received(
        object(),
        scope=SCOPE,
        billing_account_id=ACCOUNT,
        settlement_id=uuid4(),
        ports=SimpleNamespace(),
    )
    assert outcome.reason_code == "switched_off"
    assert not flows.RECEIVED_MONEY_PAYS.default


def _received(monkeypatch, documents, *, then, today, since=None):
    """Money recorded ten days on: ``then(day)`` the terms of an invoice's day,
    ``today`` those of the day it is recorded."""
    recorded = NOW + timedelta(days=10)
    world = _World(
        monkeypatch,
        trigger=documents[0].document_id,
        documents=documents,
        terms_from=since or NOW - timedelta(days=3650),
    )

    def terms(db, *, scope, account_id, at):
        value = today if at == recorded else then
        return SimpleNamespace(contract_type=SimpleNamespace(value=value))

    monkeypatch.setattr(flows, "get_effective_account_terms", terms)
    monkeypatch.setattr(flows, "resolve", lambda db, spec, *, tenant_id: True)
    monkeypatch.setattr(
        flows,
        "settlement_recorded_at",
        stand_in(flows.settlement_recorded_at, lambda *a, **k: recorded),
    )
    monkeypatch.setattr(
        flows, "loose_goodwill", stand_in(flows.loose_goodwill, lambda *a, **k: [])
    )
    reader = SimpleNamespace(read=lambda db, *, scope: world.policy)
    return flows.apply_balance_on_money_received(
        object(),
        scope=SCOPE,
        billing_account_id=ACCOUNT,
        settlement_id=uuid4(),
        ports=SettlePorts(targets=SimpleNamespace(), policy=reader),
    )


@pytest.mark.parametrize(
    ("then", "today", "paid"),
    [
        ("postpaid", "postpaid", True),
        ("postpaid", "prepaid", True),
        ("prepaid", "postpaid", True),
        ("prepaid", "prepaid", False),
    ],
)
def test_received_money_pays_after_use_then_or_today(
    monkeypatch, then, today, paid
) -> None:
    invoice = uuid4()
    outcome = _received(monkeypatch, [_doc(invoice, "100.00")], then=then, today=today)
    assert outcome.applied_document_ids == ((invoice,) if paid else ())


def test_received_money_never_guesses_for_an_invoice_before_the_first_terms(
    monkeypatch,
) -> None:
    outcome = _received(
        monkeypatch,
        [_doc(uuid4(), "100.00")],
        then="postpaid",
        today="postpaid",
        since=NOW + timedelta(days=5),
    )
    assert outcome.applied_document_ids == ()
    assert outcome.reason_code == "invoice_before_first_terms"


@pytest.mark.parametrize(("own", "paid"), [(True, True), (False, False)])
def test_received_money_and_no_default_terms(monkeypatch, own, paid) -> None:
    """D-708 on money received: an account with its own terms needs no default."""
    invoice = uuid4()
    world = _World(
        monkeypatch,
        trigger=invoice,
        documents=[_doc(invoice, "100.00")],
        terms_from=None,
        own_terms=own,
    )
    monkeypatch.setattr(flows, "resolve", lambda db, spec, *, tenant_id: True)
    monkeypatch.setattr(
        flows,
        "settlement_recorded_at",
        stand_in(flows.settlement_recorded_at, lambda *a, **k: NOW),
    )
    monkeypatch.setattr(
        flows, "loose_goodwill", stand_in(flows.loose_goodwill, lambda *a, **k: [])
    )
    reader = SimpleNamespace(read=lambda db, *, scope: world.policy)
    outcome = flows.apply_balance_on_money_received(
        object(),
        scope=SCOPE,
        billing_account_id=ACCOUNT,
        settlement_id=uuid4(),
        ports=SettlePorts(targets=SimpleNamespace(), policy=reader),
    )
    assert outcome.applied_document_ids == ((invoice,) if paid else ())
