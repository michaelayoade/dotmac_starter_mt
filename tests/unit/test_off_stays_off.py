"""A switched-off module never comes back because something failed."""

from dataclasses import dataclass
from typing import Any

import pytest
from dotmac_kernel import module_choice


@dataclass(frozen=True)
class _Spec:
    module_choice: bool = False


class _App:
    def __init__(self) -> None:
        self.gates: list[Any] = []

    def middleware(self, kind: str) -> Any:
        return self.gates.append


def test_only_sign_in_health_and_modules_answer_in_recovery() -> None:
    for path in ("/health", "/platform/login", "/platform/modules", "/static/a.css"):
        assert module_choice.allowed_in_recovery(path)
    for path in ("/", "/api/customers", "/platform/monitoring", "/health/x"):
        assert not module_choice.allowed_in_recovery(path)


def test_unreadable_in_production_stops_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable() -> Any:
        raise ConnectionError

    monkeypatch.setattr(module_choice, "_read", unreadable)
    monkeypatch.setattr(module_choice, "_WAITS", (0, 0))
    monkeypatch.setattr(module_choice, "_unread_is_released", [])
    monkeypatch.setattr(
        "dotmac_kernel.config.Settings.is_production", property(lambda self: True)
    )
    built: list[Any] = []
    with pytest.raises(module_choice.ChoiceUnreadable):
        module_choice.compose(_Spec(), built.append)  # type: ignore[type-var]
    assert not built
