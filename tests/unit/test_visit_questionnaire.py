"""The way from a visit to its questionnaire (D-1780). Written with the code;
not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.datasets import STAFF
from dotmac_work_orders import web
from dotmac_work_orders.manifest import module

TENANT = uuid4()


def _asked(
    monkeypatch: pytest.MonkeyPatch,
    *,
    may: bool = True,
    asked: bool = True,
) -> bool:
    """The owner's answer is the button's: statuses, theirs and answered once
    are the kernel's (test_questionnaire_about.py)."""
    ctx = SimpleNamespace(
        tenant_id=TENANT,
        can=lambda code: may and code == "forms.questionnaires.fill",
    )
    monkeypatch.setattr(web, "resource_named", lambda code: code)
    monkeypatch.setattr(
        web, "asked_form", lambda ctx, item, record: object() if asked else None
    )
    return web.to_answer(ctx, "work_orders.visit", str(uuid4()))


def test_the_button_is_there_while_the_visit_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _asked(monkeypatch)


@pytest.mark.parametrize("said", [{"may": False}, {"asked": False}])
def test_no_button_otherwise(monkeypatch: pytest.MonkeyPatch, said: dict) -> None:
    assert not _asked(monkeypatch, **said)


def test_staff_are_asked_until_the_visit_is_done_or_cancelled() -> None:
    found = [getattr(data.reader, "resource", None) for data in module.datasets]
    (visit,) = [r for r in found if r is not None and r.code == "work_orders.visit"]
    assert visit.asked_forms is not None
    assert visit.asked_forms[STAFF].statuses == (
        "scheduled",
        "dispatched",
        "in_progress",
        "paused",
    )
    assert not visit.asked_forms[STAFF].again


def test_work_orders_declares_the_button_and_its_page() -> None:
    assert web.BUTTON in module.record_buttons
    assert web.SURFACE in module.web_surfaces
