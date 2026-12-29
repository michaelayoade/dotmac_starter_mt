"""The account of a connection stays while payments are open on it (D-653), and
its key can still be replaced by one of the same account (D-728)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_integration import connections
from dotmac_payments import references


def test_a_timeout_is_not_the_account() -> None:
    before = {"mode": "live", "timeout_seconds": 5}
    assert connections._account_part(before) == connections._account_part(
        {"mode": "live", "timeout_seconds": 30}
    )
    assert connections._account_part(before) != connections._account_part(
        {"mode": "test", "timeout_seconds": 5}
    )


def test_a_changed_account_is_known(monkeypatch) -> None:
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    row = SimpleNamespace(connection_id=uuid4(), account_mark="a")
    monkeypatch.setattr(references, "_mark", lambda ctx, one: "b")
    assert not references._same_account(ctx, row)
    monkeypatch.setattr(references, "_mark", lambda ctx, one: "a")
    assert references._same_account(ctx, row)
    row.account_mark = None
    assert not references._same_account(ctx, row)


def test_a_new_key_of_the_same_account_is_taken_with_payments_open() -> None:
    assert "account" in connections._stopped_by(False, False)
    assert connections._stopped_by(False, True) == ()
    # saying so excuses no other change
    assert connections._stopped_by(True, True) == ("account", "place")


def test_the_days_read_again_are_not_the_account() -> None:
    before = {"account_id": "acc_1", "read_again_days": 3}
    assert connections._account_part(before) == connections._account_part(
        {"account_id": "acc_1", "read_again_days": 10}
    )
    assert connections._label("read_again_days") == (
        "Read again (days before the last reading)"
    )
