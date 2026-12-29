"""An app that keeps its settings elsewhere installs where the time zone and
date formats come from; every reader of them then asks it."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from unittest.mock import MagicMock
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel import display
from dotmac_kernel.display import DisplaySettings, install_display_source, load_display

TENANT = UUID(int=7)
LAGOS = DisplaySettings(ZoneInfo("Africa/Lagos"), "%d/%m/%Y", "%d/%m/%Y %H:%M")


@pytest.fixture(autouse=True)
def _uninstalled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(display, "_display_source", display.settings_display)


@pytest.fixture(autouse=True)
def savepoints(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The sessions here are mocks: record the savepoint instead of opening it."""
    opened: list[object] = []

    @contextlib.contextmanager
    def record(db: object) -> Iterator[None]:
        opened.append(db)
        yield

    monkeypatch.setattr(display, "conflict_savepoint", record)
    return opened


def test_the_installed_source_is_asked_for_the_tenant(
    savepoints: list[object],
) -> None:
    asked = []

    def source(db: object, tenant_id: UUID) -> DisplaySettings:
        asked.append((db, tenant_id))
        return LAGOS

    db = MagicMock()
    install_display_source(source)
    assert load_display(db, TENANT) == LAGOS
    assert asked == [(db, TENANT)]
    assert savepoints == [db]


def test_the_same_source_again_does_nothing_and_a_second_is_refused() -> None:
    def source(db: object, tenant_id: UUID) -> DisplaySettings:
        return LAGOS

    install_display_source(source)
    install_display_source(source)
    with pytest.raises(ValueError, match="one source"):
        install_display_source(lambda db, tenant_id: LAGOS)
    assert load_display(MagicMock(), TENANT) == LAGOS


@pytest.mark.parametrize("answer", [None, "Africa/Lagos", object()])
def test_an_answer_that_is_not_display_settings_is_refused(answer: object) -> None:
    install_display_source(lambda db, tenant_id: answer)  # type: ignore[arg-type,return-value]
    with pytest.raises(ValueError, match="display settings"):
        load_display(MagicMock(), TENANT)


def test_a_failing_source_is_not_replaced_by_a_default() -> None:
    def source(db: object, tenant_id: UUID) -> DisplaySettings:
        raise LookupError("no organisation")

    install_display_source(source)
    with pytest.raises(LookupError):
        load_display(MagicMock(), TENANT)
