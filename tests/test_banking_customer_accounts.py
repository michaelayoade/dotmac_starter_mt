"""Accounts customers may transfer to: the guard and the right.

Made-up data. Written, not run (no tests until phase 13). Offering, stopping,
the message and the function's answer need PostgreSQL: named as not covered.
"""

import pytest
from dotmac_banking import account_changes, customer_accounts, manifest, models
from dotmac_kernel.testing.stand_ins import stand_in


def test_the_mark_and_the_printed_words_have_their_own_right():
    assert customer_accounts.RIGHT in {p.code for p in manifest.module.permissions}
    assert customer_accounts.RIGHT != "banking.account.change"


@pytest.mark.parametrize("name", account_changes._TOLD)
def test_what_customers_read_is_not_on_the_form(name):
    from dotmac_kernel.doctype import Use

    field = models.BankAccount.__table__.c[name].info["dotmac_field"]
    assert not field.uses & Use.FORM


def test_no_customer_is_told_by_a_change():
    assert customer_accounts.NOTICE.audiences == ("administrators",)


def test_the_message_says_the_last_four_before_and_after():
    assert {"old_end", "new_end"} <= set(customer_accounts.NOTICE.variables)
    assert "{old_end}" in customer_accounts.TEXT.body


def test_a_change_nobody_is_told_of_is_refused(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_kernel.exceptions import ConflictError

    monkeypatch.setattr(
        customer_accounts,
        "raise_notice",
        stand_in(customer_accounts.raise_notice, lambda *a, **k: 0),
    )
    monkeypatch.setattr(
        customer_accounts,
        "_administrators",
        stand_in(customer_accounts._administrators, lambda *a: []),
    )
    row = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), account_name="Main")
    with pytest.raises(ConflictError):
        customer_accounts.tell_administrators(
            None, row, what="x", old_end=None, new_end=None, reason="y", actor_id="job"
        )


@pytest.mark.parametrize(("offered", "goes_on"), [(False, True), (True, False)])
def test_only_taking_away_goes_on_when_nobody_can_be_told(
    monkeypatch, offered, goes_on
):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_kernel.exceptions import ConflictError

    written = []
    monkeypatch.setattr(
        customer_accounts,
        "raise_notice",
        stand_in(customer_accounts.raise_notice, lambda *a, **k: 0),
    )
    monkeypatch.setattr(
        customer_accounts,
        "_administrators",
        stand_in(customer_accounts._administrators, lambda *a: []),
    )
    monkeypatch.setattr(
        customer_accounts,
        "write_audit_event",
        lambda db, **k: written.append(k["action"]),
    )
    db = SimpleNamespace(
        begin_nested=nullcontext, flush=lambda: None, get=lambda *a, **k: None
    )
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        account_name="Main",
        number_end="0000",
        shown_on_invoices=not offered,
        printed_account_name=None,
        printed_bank_name=None,
        printed_routing_code=None,
    )

    def act() -> None:
        customer_accounts._set(
            db,
            row,
            offered=offered,
            names=(None, None, None),
            what="x",
            reason="y",
            actor_id="job",
        )

    if goes_on:
        act()
        assert written[-1] == customer_accounts.UNTOLD_ACTION
    else:
        with pytest.raises(ConflictError):
            act()


@pytest.mark.parametrize(
    "told", [{"shown_on_invoices": True}, {"printed_account_name": "Made up"}]
)
def test_a_new_account_is_not_born_offered(told):
    from types import SimpleNamespace

    from dotmac_banking import account_changes

    row = SimpleNamespace(**(dict.fromkeys(account_changes._TOLD) | told))
    with pytest.raises(ValueError):
        account_changes._start_unoffered(None, None, row)
    with account_changes.changing_customer_details():
        account_changes._start_unoffered(None, None, row)
