"""Money held for one charge: nothing else takes it (D-407). Made-up figures."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from dotmac_billing import (
    ApplyAvailableCreditCommand,
    CorrectSettlementEarmarkV1,
    EarmarkSettlementV1,
    ReleaseEarmarkV1,
    ReverseEarmarkReleaseV1,
    SettlementEarmarkTargetV1,
    holds,
    service,
)
from dotmac_billing.earmarks import correct_settlement_earmark, earmark_settlement
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.opening_commands import ReverseOpeningAccountImportV1

from tests import test_billing_isolation as b
from tests import test_billing_non_cash_credit as runtime
from tests import test_billing_opening_cash_import as opening
from tests.money_flows_fixtures import (
    BASE,
    deposit,
    new_scope,
    scratch_database,
    seed_account,
    seed_default_terms,
    seed_invoice,
    session,
)
from tests.test_billing_settlement_earmarks import TrustedVerifier as Earmarks
from tests.unit import test_billing_opening_manifest as preflight

NOW = datetime.now(UTC)


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _world(scratch, amount: str = "40.00"):
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope)
        account = seed_account(db, scope).id
        db.commit()
    cash = deposit(scratch, scope, account, amount)
    return scope, account, cash.settlement_id


def _hold(db, scope, account, amount: str = "40.00", fact: str = "charge-1"):
    return holds.hold_money(
        db,
        scope,
        holds.HoldMoney(
            billing_account_id=account,
            amount=b._money(amount),
            why="charge",
            source_system="subscriptions",
            source_kind="recurring_charge_occurrence",
            source_fact_id=fact,
            source_fact_version="1",
            held_from=BASE,
        ),
    )


def test_no_more_is_held_than_is_free(scratch) -> None:
    scope, account, _ = _world(scratch)
    with session(scratch, scope) as db:
        _hold(db, scope, account, "30.00")
        with pytest.raises(BillingRuleViolation) as caught:
            _hold(db, scope, account, "10.01", "charge-2")
    assert caught.value.code == "hold_exceeds_free"


def test_held_money_is_not_spread_over_an_invoice(scratch) -> None:
    scope, account, _ = _world(scratch)
    with session(scratch, scope) as db:
        _hold(db, scope, account)
        owner = db.get(service.models.BillingAccount, account)
        invoice = seed_invoice(db, scope, owner, issued_at=BASE)
        with pytest.raises(BillingRuleViolation) as caught:
            service.apply_available_credit(
                db,
                scope=scope,
                command=ApplyAvailableCreditCommand(
                    account, invoice.id, b._money("40.00"), NOW, str(uuid4())
                ),
            )
    assert caught.value.code == "money_held"


def test_another_charges_invoice_cannot_take_a_hold(scratch) -> None:
    scope, account, _ = _world(scratch)
    with session(scratch, scope) as db:
        held = _hold(db, scope, account)
        owner = db.get(service.models.BillingAccount, account)
        invoice = seed_invoice(db, scope, owner, issued_at=BASE)
        with pytest.raises(BillingRuleViolation) as caught:
            holds.use_hold(
                db,
                scope,
                holds.UseHeldMoney(
                    billing_account_id=account,
                    hold_id=held.id,
                    document_id=invoice.id,
                ),
            )
    assert caught.value.code == "hold_other_invoice"


def _aside(scope, account, settlement_id, amount: str = "40.00"):
    return EarmarkSettlementV1(
        scope=scope,
        billing_account_id=account,
        settlement_id=settlement_id,
        amount=b._money(amount),
        producer_ref="sales",
        targets=(
            SettlementEarmarkTargetV1("sales", "order", "o-1", "1", b._money(amount)),
        ),
        source_ref=str(uuid4()),
        occurred_at=NOW,
    )


def test_held_money_is_not_set_aside(scratch) -> None:
    scope, account, settlement_id = _world(scratch)
    with session(scratch, scope) as db:
        _hold(db, scope, account)
        with pytest.raises(BillingRuleViolation):
            earmark_settlement(
                db, scope=scope, command=_aside(scope, account, settlement_id)
            )


def test_a_release_is_not_undone_over_a_hold(scratch) -> None:
    scope, account, settlement_id = _world(scratch)
    with session(scratch, scope) as db:
        claim = earmark_settlement(
            db, scope=scope, command=_aside(scope, account, settlement_id)
        )

        def change(value):
            return correct_settlement_earmark(
                db,
                scope=scope,
                command=CorrectSettlementEarmarkV1(scope, (claim.earmark_id,), value),
                verifier=Earmarks(),
            )

        released = change(
            ReleaseEarmarkV1(
                scope, claim.earmark_id, b._money("40.00"), str(uuid4()), NOW
            )
        )
        _hold(db, scope, account)
        with pytest.raises(BillingRuleViolation) as caught:
            change(
                ReverseEarmarkReleaseV1(
                    scope, released, b._money("40.00"), str(uuid4()), NOW
                )
            )
    assert caught.value.code == "money_held"


@pytest.fixture
def opening_scratch():
    with b._scratch_database(
        (opening.ModulePlane.TENANT, opening.ModulePlane.PLATFORM)
    ) as urls:
        with opening._opening_scratch(urls) as scoped:
            yield scoped


def test_held_opening_credit_is_neither_refunded_nor_unimported(
    opening_scratch,
) -> None:
    scope, url = runtime._scope_url(opening_scratch, "tenant")
    with opening._session(opening_scratch, url, scope) as db:
        account = opening._new_account(db, scope)
        _, receipt = opening._import(db, scope, account)
        opening._seal_window(db, scope)
        _hold(db, scope, account)  # 40 of the 60 imported
        with pytest.raises(BillingRuleViolation) as caught:
            service.record_opening_cash_refund(
                db,
                scope=scope,
                command=opening._refund(scope, receipt.lot_ids[0], "20.01"),
                verifier=opening.TrustedVerifier(),
            )
        assert caught.value.code == "money_held"
        unwind = ReverseOpeningAccountImportV1(
            scope,
            receipt.receipt_id,
            "fresh-migration-authority",
            str(uuid4()),
            preflight.NOW,
        )
        with pytest.raises(BillingRuleViolation) as caught:
            service.reverse_opening_account_import(
                db, scope=scope, command=unwind, verifier=opening.TrustedVerifier()
            )
        assert caught.value.code == "money_held"
