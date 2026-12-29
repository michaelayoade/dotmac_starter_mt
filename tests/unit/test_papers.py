"""A record's file as a plain action: declaration and where it can be taken."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.doctype import KindError
from dotmac_kernel.doctype_resource import Paper, _papered
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.record_actions import GivenFile, give, taking
from dotmac_kernel.web_surfaces import LocalizedText


def _paper(code: str, *audiences: str) -> Paper:
    return Paper(
        code,
        LocalizedText("t.paper", "Paper"),
        "t.thing.read",
        lambda ctx, record_id: GivenFile("a.pdf", "application/pdf", b"x"),
        audiences=audiences,
    )


def _model() -> type:
    kind = SimpleNamespace(
        code="thing",
        lifecycle=SimpleNamespace(actions=()),
        shown=(SimpleNamespace(audience="customer"),),
    )
    return type("M", (), {"__kind__": kind})


def test_a_paper_has_its_own_word_and_a_shown_audience() -> None:
    action = SimpleNamespace(code="download")
    assert _papered(_model(), [_paper("download", "customer")], [action], [])
    with pytest.raises(KindError):
        _papered(_model(), [_paper("change")], [], [])
    with pytest.raises(KindError):
        _papered(_model(), [_paper("download", "vendor")], [action], [])


def test_the_file_is_taken_only_where_a_file_can_land() -> None:
    made = GivenFile("a.pdf", "application/pdf", b"x")
    with pytest.raises(ActionForbidden):
        give("download", lambda: made)
    with taking() as held:
        give("download", lambda: made)
    assert held == [made]
