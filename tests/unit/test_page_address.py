"""With no address set, no address is made up and no link goes out."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel import branding, page_addresses


@pytest.mark.parametrize(
    "value", ["", None, "https://example.com", "https://example.com/", "app.test"]
)
def test_what_is_no_address(value: object) -> None:
    assert page_addresses.usable_address(value) == ""


def test_a_local_address_of_a_developer_counts() -> None:
    assert (
        page_addresses.usable_address("http://localhost:8000/")
        == "http://localhost:8000"
    )


def test_the_built_in_brand_names_no_address() -> None:
    assert branding._DEFAULTS["app_url"] == ""
    assert branding._DEFAULTS["support_email"] == ""


def test_a_page_stays_a_bare_path_without_the_address(monkeypatch) -> None:
    monkeypatch.setattr(page_addresses, "typed_address", lambda *_a: "")
    monkeypatch.setattr(page_addresses, "load_branding", lambda *_a: {"app_url": ""})
    assert page_addresses.app_address(None, uuid4()) == ""
    assert page_addresses.outside_address(None, uuid4(), "/things/1") == "/things/1"


@pytest.mark.parametrize(
    "value",
    [
        "https://name:word@app.test",
        "https://app.test/?a=1",
        "https://app.test/#a",
        "https://app test",
        "http://[",
        "https://www.example.com",
    ],
)
def test_what_is_refused_when_typed(value: str) -> None:
    assert page_addresses.checked_address(value) == ""


def test_the_typed_address_comes_before_the_built_in_one(monkeypatch) -> None:
    monkeypatch.setattr(page_addresses, "typed_address", lambda *_a: "https://app.test")
    monkeypatch.setattr(
        page_addresses, "load_branding", lambda *_a: {"app_url": "https://old.test"}
    )
    assert page_addresses.app_address(None, uuid4()) == "https://app.test"
