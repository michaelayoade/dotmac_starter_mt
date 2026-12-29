"""The buttons added to accounting, banking and tax: rights, confirms, refusals."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import dotmac_accounting.manifest as accounting
import dotmac_banking.manifest as banking
import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_tax import changes


def _buttons(resource: object) -> dict[str, tuple[object, bool]]:
    found = resource.kind.declared.spec.actions  # type: ignore[attr-defined]
    return {a.code: (a.permission, a.confirm is not None) for a in found}


def _accounting(model: str) -> dict[str, tuple[object, bool]]:
    for head in accounting._RESOURCES:
        for one in (head, *head.lines):
            if one.model.__name__ == model:
                return _buttons(one)
    raise AssertionError(model)


def test_what_an_account_is_used_for_asks_the_settings_right() -> None:
    found = _accounting("Account")
    assert found["use_for"] == ("accounting.settings.manage", True)
    for code in ("cash", "retire", "activate"):
        assert found[code] == ("accounting.account.change", True)


def test_when_tax_on_sales_is_due_asks_the_settings_right() -> None:
    found = _accounting("FiscalPeriod")
    for code in ("tax_timing", "tax_timing_withdraw"):
        assert found[code] == ("accounting.settings.manage", True)


def test_a_line_is_booked_or_called_the_same_by_who_may_match() -> None:
    found = _buttons(banking._LINE)
    for code in ("match", "book_by_rule", "not_double", "same"):
        assert found[code][0] == "banking.statement.match"
    assert found["same"][1] and found["not_double"][1]


def test_booking_a_transfer_and_withdrawing_a_note_are_confirmed() -> None:
    assert _buttons(banking._TRANSFER)["book"] == ("banking.transfer.change", True)
    assert _buttons(banking._SEEN)["withdraw"] == ("banking.statement.match", True)


def test_a_rate_by_bands_is_not_changed_by_the_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = SimpleNamespace(
        calculation_method="band",
        tax_code_id=uuid4(),
        jurisdiction_id=uuid4(),
        version=1,
    )
    monkeypatch.setattr(changes, "_mine", stand_in(changes._mine, lambda *args: old))
    with pytest.raises(ConflictError):
        changes.change_rate(
            SimpleNamespace(), str(uuid4()), {"from": "2026-01-01", "value": "5"}
        )


def test_a_new_classification_is_the_next_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = SimpleNamespace(id=uuid4())
    seen = []
    monkeypatch.setattr(changes, "_mine", stand_in(changes._mine, lambda *args: code))
    monkeypatch.setattr(changes, "person_asking", lambda db: "person")
    monkeypatch.setattr(changes, "refused", lambda work: work())
    monkeypatch.setattr(
        changes.service,
        "publish_tax_subject_classification",
        stand_in(
            changes.service.publish_tax_subject_classification,
            lambda db, **said: seen.append(said),
        ),
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda query: 2),
        tenant_id=uuid4(),
        actor_id=str(uuid4()),
        now=None,
    )
    changes.classify(
        ctx,
        str(code.id),
        {
            "subject_kind": "party",
            "subject": "made-up",
            "category": "standard",
            "basis": "made-up basis",
            "from": "2026-01-01",
        },
    )
    assert seen[0]["command"].version == 3
