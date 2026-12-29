"""A customer is found by a key another module keeps, only by who may read it.
Written new, not run."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest
from dotmac_customers import found_by
from dotmac_ipam import asked


def test_a_key_is_asked_only_of_who_holds_its_right(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account, looked = uuid4(), []

    def find(db: object, tenant_id: object, words: str, limit: int) -> list:
        looked.append(words)
        return [(account, "Login ada")]

    monkeypatch.setattr(
        found_by, "keys", lambda: (found_by.SearchKey("login", "net.read", find),)
    )
    none = found_by.found(None, uuid4(), "ada", lambda code: False)  # type: ignore[arg-type]
    assert (none, looked) == ({}, [])
    some = found_by.found(None, uuid4(), " ada ", lambda code: code == "net.read")  # type: ignore[arg-type]
    assert (some, looked) == ({account: "Login ada"}, ["ada"])


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("192.0.2.7", ("192.0.2.7", None)),
        ("192.0.2.7 2026-03-01", ("192.0.2.7", date(2026, 3, 1))),
        ("192.0.2.7 on 2026-03-01", ("192.0.2.7", date(2026, 3, 1))),
        ("2001:DB8::1", ("2001:db8::1", None)),
        ("192.0.2", None),
        ("Ada Lovelace", None),
        ("192.0.2.7 yesterday", None),
    ],
)
def test_what_is_an_address_search(words: str, expected: object) -> None:
    assert asked(words) == expected
