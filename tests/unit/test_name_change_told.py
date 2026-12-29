"""Staff hear of a change of name, the customer of the answer (D-719)."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers import name_change
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in

_T, _ID = UUID(int=1), UUID(int=2)


def _ctx(row, account=None):
    rows = {name_change.NameChange: row, name_change.CustomerAccount: account}
    db = SimpleNamespace(get=lambda model, *a, **k: rows[model], flush=lambda: None)
    return SimpleNamespace(db=db, tenant_id=_T, actor_id=str(_ID), can=lambda _r: True)


def _row(status="asked"):
    return SimpleNamespace(
        id=_ID, tenant_id=_T, status=status, old_name="Ade Ltd", customer_id=_ID
    )


def test_a_waiting_request_is_withdrawn() -> None:
    row = _row()
    name_change._withdraw(_ctx(row), _ID, key=None)
    assert row.status == "withdrawn"


def test_an_answered_one_is_not_withdrawn() -> None:
    with pytest.raises(ActionRefused):
        name_change._withdraw(_ctx(_row("accepted")), _ID, key=None)


def test_a_newer_name_is_not_written_over() -> None:
    account = SimpleNamespace(display_name="Ade Holdings")
    with pytest.raises(ActionRefused):
        name_change._accept(_ctx(_row(), account), _ID, key=None)


def test_both_messages_are_declared() -> None:
    assert [one.code for one in name_change.TEXTS] == [
        name_change.ASKED_NOTICE.code,
        name_change.ANSWERED_NOTICE.code,
    ]


@pytest.mark.parametrize(("still_signs_in", "also"), [(True, True), (False, False)])
def test_the_colleague_who_asked_hears_the_answer_too(
    monkeypatch, still_signs_in, also
) -> None:
    company, colleague = UUID(int=3), UUID(int=4)
    account = SimpleNamespace(id=_ID, party_id=company)
    row = SimpleNamespace(
        id=_ID, customer_id=_ID, new_name="Ade Holdings", asked_by=colleague
    )
    sent: list[dict] = []
    monkeypatch.setattr(name_change, "someone_signs_in", lambda *a, **k: still_signs_in)
    monkeypatch.setattr(
        name_change,
        "raise_notice",
        stand_in(name_change.raise_notice, lambda *a, **k: sent.append(k)),
    )
    ctx = _ctx(row, account)
    ctx.now = None

    name_change._tell_answer(ctx, row, "accepted")

    told = [company, colleague] if also else [company]
    assert sent[0]["audiences"] == {"customer": told}
