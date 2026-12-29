"""Assets kept as things only. Written, not run."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions, books, settings
from dotmac_assets.models import Asset
from dotmac_kernel import record_actions
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import NotFoundError


@pytest.mark.parametrize(
    ("value", "active", "refused"),
    [(False, uuid4(), True), (False, None, False), (True, uuid4(), False)],
)
def test_values_go_off_only_with_nothing_on_the_books(value, active, refused):
    db = SimpleNamespace(scalar=lambda query: active)
    if not refused:
        settings._nothing_on_the_books(db, uuid4(), value)
        return
    with pytest.raises(ValueError):
        settings._nothing_on_the_books(db, uuid4(), value)


def test_no_cost_is_recorded_with_values_off(monkeypatch):
    monkeypatch.setattr(books, "values_on", lambda *a: False)
    with pytest.raises(books.AssetConflict, match="switched off"):
        books.record_cost(
            None,
            tenant_id=uuid4(),
            asset_id=uuid4(),
            category_id=uuid4(),
            cost=None,
            currency="XTS",
        )


@pytest.mark.parametrize(
    ("ledger_only_absent", "values", "retires"),
    [(False, True, False), (False, False, True), (True, True, True)],
)
def test_a_disposal_retires_at_approval_without_books_or_values(
    monkeypatch, ledger_only_absent, values, retires
):
    monkeypatch.setattr(actions, "_without_books", ledger_only_absent)
    monkeypatch.setattr(actions, "_values", lambda *a: values)
    assert actions._retires_at_approval(None, uuid4()) is retires


def test_what_values_off_refuses_is_not_offered(monkeypatch):
    monkeypatch.setattr(settings, "values_on", lambda *a: False)
    monkeypatch.setitem(
        record_actions._OFFERED, (Asset, "record_cost"), settings.values_kept
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    assert not record_actions.offered_now(Asset, "record_cost", ctx)
    assert record_actions.offered_now(Asset, "put_in_use", ctx)


def test_what_is_not_offered_is_refused_to_other_code_too(monkeypatch):
    """K1: automations and other modules come by ``carry_out``."""
    monkeypatch.setitem(
        record_actions._OFFERED, (Asset, "record_cost"), lambda ctx: False
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(NotFoundError, match="no such action"):
        record_actions.carry_out(
            ctx, Asset, "record_cost", uuid4(), key=Key("job", "k1")
        )
