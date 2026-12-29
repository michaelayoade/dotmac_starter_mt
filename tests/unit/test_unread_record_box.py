"""D-1744: an optional box for a record of a kind the person may not read is not
drawn, what the record holds there stays, and nobody else's road changes.
Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.lists import ActionField, ActionSpec, clean_action_values
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace import list_ops

_HELD = "11111111-1111-1111-1111-111111111111"


def _box(required: bool = False) -> ActionField:
    return ActionField(
        "ticket",
        LocalizedText("zzm.ticket", "Ticket"),
        kind="record",
        record="ticket",
        required=required,
    )


def _action(*fields: ActionField, **more: Any) -> ActionSpec:
    return ActionSpec(
        "press",
        LocalizedText("zzm.press", "Press"),
        "zzm.change",
        lambda *a: None,
        fields=fields,
        **more,
    )


def _page(may_read: bool) -> tuple[Any, Any]:
    registry = SimpleNamespace(
        kinds=lambda: ("ticket",),
        may_read=lambda ctx, kind: may_read,
        ref=lambda ctx, kind, value: None,
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(record_registry=registry))
    )
    opened = SimpleNamespace(
        ctx=SimpleNamespace(),
        label=lambda text: text.default,
        spec=SimpleNamespace(
            code="zzm",
            reader=SimpleNamespace(records=lambda ctx, ids: {ids[0]: {"id": ids[0]}}),
        ),
    )
    return request, opened


@pytest.mark.parametrize(
    ("may_read", "required", "drawn"),
    [(False, False, []), (True, False, ["ticket"]), (False, True, ["ticket"])],
)
def test_the_box_is_drawn_for_who_may_read_or_must_fill(
    may_read: bool, required: bool, drawn: list[str]
) -> None:
    request, opened = _page(may_read)
    views = list_ops._field_views(
        opened, request, _action(_box(required)), {"ticket": _HELD}, {}
    )
    assert [view["name"] for view in views] == drawn
    assert all(view["value"] == "" for view in views if not may_read)


@pytest.mark.parametrize(("may_read", "kept"), [(False, {"ticket": _HELD}), (True, {})])
def test_what_is_held_is_read_by_the_server_and_carried(
    may_read: bool, kept: dict[str, str]
) -> None:
    request, opened = _page(may_read)
    action = _action(_box(), initial=lambda ctx, row: {"ticket": _HELD})
    assert list_ops._kept_unread(request, opened, action, "r1") == kept


def test_a_carried_value_is_saved_without_the_persons_read_right() -> None:
    records = SimpleNamespace(exists=lambda ctx, kind, value: False)
    clean = clean_action_values(
        None,
        _action(_box()),
        {"ticket": _HELD},
        records=records,
        kept={"ticket": _HELD},
    )
    assert clean == {"ticket": _HELD}


def test_without_being_carried_an_unread_record_is_not_found_as_before() -> None:
    """The road of the API, an import and an automation: they pass no ``kept``."""
    records = SimpleNamespace(exists=lambda ctx, kind, value: False)
    with pytest.raises(Exception, match="ticket"):
        clean_action_values(None, _action(_box()), {"ticket": _HELD}, records=records)


def test_a_compulsory_box_is_never_carried_past_its_check() -> None:
    records = SimpleNamespace(exists=lambda ctx, kind, value: False)
    with pytest.raises(Exception, match="ticket"):
        clean_action_values(
            None,
            _action(_box(required=True)),
            {"ticket": _HELD},
            records=records,
            kept={"ticket": _HELD},
        )
