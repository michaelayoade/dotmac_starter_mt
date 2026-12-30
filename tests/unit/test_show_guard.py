"""An identity number is shown only to who holds the opening record's right, and
(by setting) who says why."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import doctype_resource
from dotmac_party import identity_record, openers


def _ctx(*held: str) -> SimpleNamespace:
    return SimpleNamespace(db=None, tenant_id=uuid4(), can=lambda code: code in held)


def test_without_the_customer_right_the_number_is_not_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opening = (SimpleNamespace(identity_right="customers.identity"),)
    monkeypatch.setattr(openers, "opening", lambda *args: opening)
    row = SimpleNamespace(party_id=uuid4())
    ctx = _ctx("party.identity.read", "party.identity.show")
    assert not identity_record._may_show(ctx, row, "n")  # type: ignore[arg-type]
    holder = _ctx("customers.identity")
    assert identity_record._may_show(holder, row, "n")  # type: ignore[arg-type]


def test_the_guard_refuses_the_show(monkeypatch: pytest.MonkeyPatch) -> None:
    said = SimpleNamespace(show="party.identity.show")
    row = SimpleNamespace()
    monkeypatch.setattr(doctype_resource, "_secret_row", lambda *a, **k: (row, said))
    item = SimpleNamespace(show_guard=lambda ctx, row, name: False)
    with pytest.raises(doctype_resource.ActionNotFound):
        doctype_resource.show_secret(
            _ctx("party.identity.show"),  # type: ignore[arg-type]
            item,  # type: ignore[arg-type]
            "1",
            "number",
        )


@pytest.mark.parametrize(
    ("reason", "value", "held"),
    [
        ("paying 0123 456 789", "0123456789", True),
        ("payment run", "0123456789", False),
        ("blood group O+ needed", "O+", True),
        ("a doctor asked", "O+", False),
    ],
)
def test_the_reason_does_not_hold_the_value(
    reason: str, value: str, held: bool
) -> None:
    assert doctype_resource._says(reason, value) is held
