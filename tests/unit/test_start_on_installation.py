"""Services hands an installed service to subscriptions' own start, as staff
would be asked, and the listed plans are what installation starts.

New from the definitions; not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import dotmac_services.settings as settings
from dotmac_kernel.web_surfaces import STAFF
from dotmac_services import installed_link


def test_the_start_is_subscriptions_own_command(monkeypatch) -> None:
    asked: list[tuple] = []
    monkeypatch.setattr(
        installed_link,
        "start_installed",
        lambda ctx, contract_id, key: asked.append((ctx, contract_id, key)),
    )
    monkeypatch.setattr(
        installed_link,
        "settings_display",
        lambda *a: SimpleNamespace(timezone=UTC),
    )
    subscription, installed = uuid4(), datetime(2026, 12, 3, 9, tzinfo=UTC)
    installed_link.start(object(), uuid4(), subscription, "job:1", installed)
    ((ctx, contract_id, key),) = asked
    assert contract_id == subscription
    assert ctx.audience == STAFF
    assert ctx.actor_id == "job:1"
    assert ctx.now == installed  # the day of installation, not of the run
    assert str(subscription) in str(key)


def test_listed_plans_are_read_without_blanks(monkeypatch) -> None:
    monkeypatch.setattr(settings, "resolve_value", lambda *a, **k: " home, ,office ")
    assert settings.start_on_install_codes(object(), uuid4()) == {"home", "office"}


def test_nothing_listed_means_nothing_starts(monkeypatch) -> None:
    monkeypatch.setattr(settings, "resolve_value", lambda *a, **k: "")
    assert settings.start_on_install_codes(object(), uuid4()) == frozenset()
