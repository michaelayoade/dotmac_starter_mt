"""Every move of a ticket, a conversation and a reply for later has a road the
framework accepts. Not run."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_inbox.models import LaterReply
from dotmac_inbox.screens.definitions import DELIVER, LaterStatus
from dotmac_inbox.screens.manifest import module as inbox_module
from dotmac_kernel.doctype import kind_of
from dotmac_ticketing import Status, actions
from dotmac_ticketing.models import TenantTicket


def _steps(model: type) -> dict[str, object]:
    return {s.code: s for s in kind_of(model.__table__).lifecycle.actions}


def test_a_merge_is_a_declared_move() -> None:
    merge = _steps(TenantTicket)["merge"]
    assert merge.to == Status.MERGED.value
    assert Status.RESOLVED.value not in merge.from_states


def test_only_the_answer_to_a_confirmation_moves_without_a_press() -> None:
    followed = {c for c, step in _steps(TenantTicket).items() if step.follows}
    assert followed == {"close", "reopen"}


def test_no_role_holds_the_delivery_jobs_right() -> None:
    held = {p.code: p.default_roles for p in inbox_module.permissions}
    assert not held[DELIVER]
    for code, target in (
        ("sent", LaterStatus.SENT),
        ("not_sent", LaterStatus.NOT_SENT),
    ):
        step = _steps(LaterReply)[code]
        assert (step.right, step.to) == (DELIVER, target.value)


def test_a_move_outside_the_page_goes_the_screens_road(monkeypatch) -> None:
    asked: list[object] = []
    monkeypatch.setattr(actions, "_ROAD", [lambda db, **kw: asked.append(kw)])
    actions.move_by_road(SimpleNamespace(), target=Status.OPEN)
    assert asked == [{"target": Status.OPEN}]
