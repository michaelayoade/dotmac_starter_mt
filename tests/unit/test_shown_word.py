"""Who sees what a point's entries give, said by its owner."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.contributions import (
    Ask,
    ContributionError,
    ContributionRegistry,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.point_calls import wrapped

from scripts.relationship_contract import _shown_to


def test_a_page_call_cannot_say_it_shows_nothing() -> None:
    assert Ask("lines", when="page", shown="nothing").refusal()
    assert not Ask("run", when="save", shown="nothing").refusal()
    assert Ask("lines", when="page", shown="asker:").refusal()


def test_the_entry_s_own_fields_are_said_beside_its_calls() -> None:
    point = SimpleNamespace(
        asks=(Ask("a", when="save", shown="nothing"),), shown="asker:m.rows"
    )
    said = SimpleNamespace(
        lists={"m.rows": SimpleNamespace(read="m.read")}, datasets={}
    )
    out: dict[str, str] = {}
    _shown_to(out, point, said)
    assert out["visibility"] == "by hand: through m.rows"


def test_a_point_that_says_no_calls_cannot_say_who_sees() -> None:
    with pytest.raises(ContributionError):
        ExtensionPoint("m.p", Partner, shown="nothing")


def test_one_call_that_says_nothing_leaves_the_point_open() -> None:
    point = SimpleNamespace(
        asks=(Ask("a", when="save", shown="nothing"), Ask("b", when="save")), shown=""
    )
    out: dict[str, str] = {}
    _shown_to(out, point, SimpleNamespace())
    assert not out


def test_the_right_is_read_from_the_named_page() -> None:
    said = SimpleNamespace(
        lists={"m.rows": SimpleNamespace(read="m.read")}, datasets={}
    )
    out: dict[str, str] = {}
    _shown_to(out, SimpleNamespace(asks=(), shown="asker:m.rows"), said)
    assert out["read"] == "by hand: m.read, the right of m.rows"


def test_a_called_object_with_attributes_is_refused_at_start() -> None:
    class Reasons:
        right = "m.read"

        def __call__(self) -> None:
            return None

    point = ExtensionPoint("m.q", Partner, asks=(Ask("target", when="page"),))
    with pytest.raises(ContributionError):
        wrapped(point, Partner("m.entry", Reasons()))


def _wrong(*asks: Ask) -> list[str]:
    """What the start refuses of one point's words."""
    owner = ModuleManifest(
        code="m",
        version="1.0.0",
        extension_points=(ExtensionPoint("m.p", Partner, asks=asks),),
    )
    registry = ContributionRegistry([owner])
    return registry.wrong_names(registry.names())


def test_a_made_up_name_among_several_askers_is_refused_at_start() -> None:
    wrong = _wrong(Ask("a", when="save", shown="asker:m.made_up,m.invented"))
    assert len(wrong) == 2 and "'m.made_up'" in wrong[0]


@pytest.mark.parametrize(
    "shown",
    [
        "asker:*",
        "asker:all",
        "asker:m.*",
        "asker:m.rows,*",
        "asker:m.rows,",
        "asker:m.rows,m.rows",
        "outsider:*",
        "outsider:m.a,m.a",
        "outsider:m.a;asker:m.b",
        "own_right;outsider:m.a",
    ],
)
def test_no_wildcard_no_all_and_no_other_joining(shown: str) -> None:
    assert Ask("a", when="save", shown=shown).refusal()


def test_an_outsider_on_a_kind_without_an_own_page_is_refused_at_start() -> None:
    wrong = _wrong(Ask("a", when="save", shown="outsider:m.no_page"))
    assert len(wrong) == 1 and "m.no_page" in wrong[0]


def test_entry_right_needs_an_entry_that_names_a_right() -> None:
    asks = (Ask("a", when="save", shown="entry_right"),)
    with pytest.raises(ContributionError, match="entry_right"):
        ExtensionPoint("m.p", Partner, asks=asks)
    with pytest.raises(ContributionError, match="entry_right"):
        ExtensionPoint("m.p", Partner, asks=(), shown="entry_right")
    ExtensionPoint("m.p", Partner, asks=asks, names={"permission": "right"})


def test_the_register_reads_the_new_words() -> None:
    said = SimpleNamespace(
        lists={
            "m.rows": SimpleNamespace(read="m.read"),
            "n.rows": SimpleNamespace(read="n.read"),
        },
        datasets={},
        kind=lambda name: (SimpleNamespace(read="m.read"), None),
    )
    out: dict[str, str] = {}
    asks = (
        Ask("a", when="save", shown="asker:m.rows,n.rows;outsider:m.thing"),
        Ask("b", when="save", shown="entry_right"),
    )
    _shown_to(out, SimpleNamespace(asks=asks, shown=""), said)
    assert "m.read, the right of m.rows; n.read, the right of n.rows" in out["read"]
    assert "their own m.thing" in out["visibility"]
    assert "the right the entry names" in out["visibility"]
