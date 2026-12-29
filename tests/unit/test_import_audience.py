"""Who may open a run: each protection of the audience on its own."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_imports import access, service
from dotmac_imports.contracts import ImportRefused
from dotmac_kernel.models import Party
from dotmac_kernel.signed_in import SignedInPerson


def signed_in(audience: str | None) -> SignedInPerson:
    return SignedInPerson(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        display_name="Somebody",
        email=None,
        audience=audience,
        permissions=frozenset(),
    )


def test_a_person_who_names_no_audience_is_refused() -> None:
    for person in (signed_in(None), signed_in(""), Party()):
        with pytest.raises(ImportRefused, match="person_refused"):
            access.audience_of(person)
    assert access.audience_of(signed_in("customer")) == "customer"


def test_linked_records_are_asked_as_the_runs_audience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    class Spy:
        def __init__(self, db: Any, caller: Any, audience: str, home: str = "") -> None:
            asked.append(audience)

        def key(self, code: str, text: str) -> str:
            return text

    monkeypatch.setattr(service, "Records", Spy)
    run = SimpleNamespace(
        formats=None, protective_apostrophe=False, audience="customer"
    )
    kind = SimpleNamespace(code="widgets.widget", fields=None, record_key=None)
    service.records_of(None, None, run, kind, [])  # type: ignore[arg-type]
    assert asked == ["customer"]
