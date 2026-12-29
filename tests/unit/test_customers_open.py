"""A composed app can open a customer. New tests, unrun; the save itself against
a database is played by the money scenarios."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_customers import lists
from dotmac_customers.lists import CREATE
from dotmac_customers.standard import STANDARD_PORTS
from dotmac_kernel.lists import ActionRefused


def test_the_standard_ports_name_the_customer_kind() -> None:
    assert "customer" in STANDARD_PORTS.entities.kinds


def test_a_contact_and_an_address_are_asked_with_the_customer() -> None:
    asked = {field.name for field in CREATE.fields}
    assert {"contact_first_name", "contact_phone", "address_area"} <= asked
    assert not [
        f
        for f in CREATE.fields
        if f.required and f.name.startswith("c") and "_" in f.name
    ]


def test_a_held_customer_is_not_named_to_somebody_who_cannot_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = uuid.uuid4()
    monkeypatch.setattr(lists, "_same", lambda *args: held)
    values = {"kind": "company", "name": "Made Up Ltd", "phone": "0000000000"}
    reader = SimpleNamespace(can=lambda right: True)
    other = SimpleNamespace(can=lambda right: right != lists.READ)
    assert lists._create(reader, "", values, None) == str(held)  # type: ignore[arg-type]
    with pytest.raises(ActionRefused) as refused:
        lists._create(other, "", values, None)  # type: ignore[arg-type]
    assert refused.value.word == lists.REFUSED["ask"]
