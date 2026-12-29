"""Only somebody who may open a record is mentioned on it (written, not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import doctype_resource
from dotmac_kernel.record_comments import CommentRefused
from dotmac_records import mentions


def test_a_person_who_may_not_open_it_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept: list = []
    road = SimpleNamespace(mention=lambda *args: kept.append(args))
    monkeypatch.setattr(doctype_resource, "record_comments_road", lambda: road)
    monkeypatch.setattr(doctype_resource, "may_open", lambda *args: False)
    with pytest.raises(CommentRefused):
        doctype_resource.mention(object(), "inbox.conversation", uuid4(), [uuid4()])
    assert kept == []


def test_nobody_named_is_nothing_to_do() -> None:
    doctype_resource.mention(object(), "inbox.conversation", uuid4(), [])


def test_a_person_who_sees_by_a_wider_right_hears_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The waiting row and the mention read through one function, so one who
    was allowed to be mentioned is shown it."""
    asked: list = []
    monkeypatch.setattr(
        doctype_resource,
        "readable_by",
        lambda ctx, person, code, ids: asked.append(code) or {ids[0]: {}},
    )
    assert doctype_resource.may_open(object(), uuid4(), "inbox.conversation", uuid4())
    assert mentions.readable_by is not None and asked == ["inbox.conversation"]
