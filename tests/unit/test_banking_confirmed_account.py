"""A person's confirmation stands in for the name check only where none can be
asked, and never over an answer the bank gave."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_banking import private_lines
from dotmac_banking.bankfile import name_refusal


def _check(status: str) -> SimpleNamespace:
    return SimpleNamespace(status=status, confirmed_at=None)


@pytest.mark.parametrize(
    "status, connected, passes",
    [
        (None, False, True),
        (None, True, False),
        ("not_found", False, False),
        ("differs", False, False),
    ],
)
def test_where_a_confirmation_counts(status, connected: bool, passes: bool) -> None:
    check = None if status is None else _check(status)
    why = name_refusal(check, needed=True, connected=connected, confirmed=True)
    assert (why == "") is passes


@pytest.mark.parametrize("status, stopped", [("not_found", True), ("differs", True)])
def test_a_no_after_the_file_is_made_stops_the_line(status, stopped: bool) -> None:
    assert bool(name_refusal(_check(status), needed=False)) is stopped


def test_a_private_confirmation_is_hidden_without_the_sources_right(
    monkeypatch,
) -> None:
    monkeypatch.setattr(private_lines, "private_rights", lambda: {"pay": "pay.see"})

    def shown(holds: bool) -> str:
        viewer = SimpleNamespace(holds=lambda right: holds)
        return str(private_lines.confirmation_filter(viewer))

    assert "source_kind" in shown(False)
    assert "source_kind" not in shown(True)
