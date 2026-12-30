"""The visitor door answers as a page that does not exist unless visitors are
switched on, the connection is on and the website is on its list."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_integration import visitors
from fastapi import HTTPException

SITE = "https://www.example.com"


class _Db:
    """Answers the one query of the door: the capabilities switched on."""

    def __init__(self, capabilities: list[str]) -> None:
        self.capabilities = capabilities

    def execute(self, _query: Any) -> Any:
        return SimpleNamespace(scalars=lambda: self.capabilities)


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    held: dict[str, Any] = {"open": True, "state": "enabled", "websites": [SITE]}
    door = SimpleNamespace(capability_id="messaging.visitor.v1")
    monkeypatch.setattr(visitors, "portal_open", lambda db, t, who: held["open"])
    monkeypatch.setattr(
        visitors.connections,
        "get",
        lambda db, t, i: SimpleNamespace(id=i, state=held["state"]),
    )
    monkeypatch.setattr(
        visitors.connections,
        "current_revision",
        lambda db, i: SimpleNamespace(config_json={"websites": held["websites"]}),
    )
    monkeypatch.setattr(visitors, "_doors", lambda: {door.capability_id: door})
    held["noted"] = []
    monkeypatch.setattr(visitors, "_note", lambda *args: held["noted"].append(args[-1]))
    return held


def _let_in(
    origin: str, capabilities: list[str] | None = None, over: int | None = None
) -> str:
    request = SimpleNamespace(
        client=SimpleNamespace(host="192.0.2.7"),
        headers={"origin": origin} if origin else {},
        state=SimpleNamespace(open_page_refused=over),
    )
    found = visitors._let_in(
        request,  # type: ignore[arg-type]
        _Db(["messaging.visitor.v1"] if capabilities is None else capabilities),  # type: ignore[arg-type]
        SimpleNamespace(id=uuid4()),  # type: ignore[arg-type]
        str(uuid4()),
    )
    return found[1]


def test_a_listed_website_is_let_in(state: dict[str, Any]) -> None:
    assert _let_in(SITE) == SITE


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "null",
        "https://example.org",
        "http://www.example.com",
        "https://www.example.com.example.org",
        "https://www.example.com:8443",
    ],
)
def test_a_website_not_on_the_list_is_not(state: dict[str, Any], origin: str) -> None:
    with pytest.raises(HTTPException) as caught:
        _let_in(origin)
    assert caught.value.status_code == 404


@pytest.mark.parametrize(
    "change",
    [{"open": False}, {"state": "disabled"}, {"websites": []}],
)
def test_switched_off_or_unlisted_is_the_same_nothing(
    state: dict[str, Any], change: dict[str, Any]
) -> None:
    # asked on every call, so an open chat ends with it
    assert _let_in(SITE) == SITE
    state.update(change)
    with pytest.raises(HTTPException) as caught:
        _let_in(SITE)
    assert caught.value.status_code == 404


def test_a_capability_switched_off_shuts_the_door(state: dict[str, Any]) -> None:
    with pytest.raises(HTTPException):
        _let_in(SITE, [])


@pytest.mark.parametrize("over", [413, 429, 503])
def test_a_refusal_is_said_only_where_the_door_is_open(
    state: dict[str, Any], over: int
) -> None:
    with pytest.raises(HTTPException) as caught:
        _let_in(SITE, over=over)
    assert caught.value.status_code == over
    assert caught.value.headers is not None
    assert caught.value.headers["Access-Control-Allow-Origin"] == SITE
    state["open"] = False
    with pytest.raises(HTTPException) as shut:
        _let_in(SITE, over=over)
    assert (shut.value.status_code, shut.value.headers) == (404, None)


def test_the_start_can_see_that_the_door_checks_who_asks() -> None:
    assert getattr(visitors.admitted, "__dotmac_checks_visitor_key__", False)


def test_what_is_counted_as_gone_wrong(state: dict[str, Any]) -> None:
    for origin, over in (("https://example.org", None), (SITE, 429), (SITE, 503)):
        with pytest.raises(HTTPException):
            _let_in(origin, over=over)
    assert state["noted"] == ["website_not_listed", "too_many", "later"]
    # a shut door counts nothing
    state["noted"].clear()
    state["open"] = False
    with pytest.raises(HTTPException):
        _let_in("https://example.org")
    assert state["noted"] == []


def test_an_unencrypted_website_is_on_no_list() -> None:
    assert visitors.websites_of({"websites": ["http://www.example.com"]}) == set()
