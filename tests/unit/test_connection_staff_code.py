"""Retiring a connection staff sign in with, or taking over its links, asks the
users right and the own code, as saving it does (D-883). Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import web
from dotmac_kernel import staff_sign_in
from dotmac_kernel.lists import ActionRefused

_PRESSES = (
    (web.retire, {"for_good": "on"}),
    (web.take_over_links, {"same_app": "on", "old_id": str(uuid4()), "kind": "k"}),
)


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.done: list[str] = []
        self.shown: list[str] = []
        self.staff_use = True
        self.may = True
        self.connection = uuid4()
        monkeypatch.setattr(
            web, "_found", lambda *a: SimpleNamespace(id=self.connection)
        )
        monkeypatch.setattr(web, "_go", lambda *a: "went")
        monkeypatch.setattr(
            web,
            "_detail",
            lambda *a, errors, **k: self.shown.append(errors[""]) or "shown",
        )
        monkeypatch.setattr(
            web.connections, "retire", lambda *a, **k: self.done.append("retire")
        )
        monkeypatch.setattr(
            web.mapping, "take_over", lambda *a, **k: self.done.append("take_over")
        )
        monkeypatch.setattr(
            staff_sign_in,
            "on_codes",
            lambda *a: [str(self.connection)] if self.staff_use else [],
        )
        monkeypatch.setattr(staff_sign_in, "links", lambda *a, **k: [])
        monkeypatch.setattr(staff_sign_in, "authorize_party", lambda *a, **k: self.may)
        monkeypatch.setattr(staff_sign_in, "confirm_self", self._confirm)

    def _confirm(self, tenant: object, actor: object, code: str) -> None:
        if code != "123456":
            raise ActionRefused("own_code_wrong")

    def press(self, view: object, form: dict[str, str], code: str) -> None:
        who = SimpleNamespace(id=uuid4())
        sent = {**form, "own_code": code}
        view(None, self.connection, sent, None, who, who)  # type: ignore[operator]


@pytest.mark.parametrize(("view", "form"), _PRESSES)
def test_staff_connection_is_left_on_without_right_and_code(
    monkeypatch: pytest.MonkeyPatch, view: object, form: dict[str, str]
) -> None:
    world = _World(monkeypatch)
    world.may = False
    world.press(view, form, "123456")
    world.may = True
    world.press(view, form, "")
    world.press(view, form, "000000")
    assert world.done == [] and len(world.shown) == 3
    world.press(view, form, "123456")
    assert len(world.done) == 1


@pytest.mark.parametrize(("view", "form"), _PRESSES)
def test_a_connection_staff_do_not_use_asks_nothing(
    monkeypatch: pytest.MonkeyPatch, view: object, form: dict[str, str]
) -> None:
    world = _World(monkeypatch)
    world.staff_use, world.may = False, False
    world.press(view, form, "")
    assert len(world.done) == 1 and world.shown == []
