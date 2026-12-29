"""An order line's "Running" names the subscription only to whoever reads
subscriptions (D-1007). Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import viewer_rights
from dotmac_sales import handover
from dotmac_sales.definitions import ORDER
from dotmac_subscriptions.sold import _LineWork

_READ = "subscriptions.subscription.read"
_WORDS = "Subscription SVC-1 is running. Ending it gives nothing back."


def _maker(monkeypatch: pytest.MonkeyPatch, words: str) -> None:
    maker = SimpleNamespace(
        running=lambda db, tenant, line: words, running_right=_LineWork.running_right
    )
    monkeypatch.setattr(
        handover, "active_contributions", lambda point: [SimpleNamespace(target=maker)]
    )


def _shown(held: set[str]) -> str:
    return handover.running_shown(None, uuid4(), uuid4(), held.__contains__)


@pytest.mark.parametrize(("held", "said"), [({_READ}, _WORDS), (set(), "Running")])
def test_the_words_go_to_whoever_reads_subscriptions(
    monkeypatch: pytest.MonkeyPatch, held: set[str], said: str
) -> None:
    _maker(monkeypatch, _WORDS)

    assert _LineWork.running_right == _READ
    assert _shown(held) == said
    # ending and refusing to cancel still go by the words
    assert handover.running(None, uuid4(), uuid4()) == _WORDS


def test_nothing_running_says_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _maker(monkeypatch, "")

    assert _shown(set()) == ""


def test_without_subscriptions_nothing_is_said_or_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handover, "active_contributions", lambda point: [])
    monkeypatch.setattr(
        viewer_rights,
        "active_permissions",
        lambda: SimpleNamespace(codes=lambda: []),
    )

    assert _shown(set()) == ""
    assert viewer_rights.rights_where_installed(_READ)() == ()


def test_the_lines_own_list_looks_the_right_up_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        viewer_rights,
        "active_permissions",
        lambda: SimpleNamespace(codes=lambda: [_READ]),
    )
    (line,) = ORDER.lines

    assert _READ in line.asks_rights()
