"""What may leave, and how the two sides are compared."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel.datasets import Use
from dotmac_kernel.resource_api import digest_pairs, open_fields


def _column(name: str, **given: object) -> SimpleNamespace:
    said = {"uses": Use.API, "private": False, "permission": None} | given
    return SimpleNamespace(name=name, **said)


def test_only_fields_marked_for_the_api_are_offerable() -> None:
    columns = [
        _column("name"),
        _column("unmarked", uses=None),
        _column("screen_only", uses=Use(0)),
        _column("private", private=True),
        _column("restricted", permission="party.secret.view"),
    ]

    assert open_fields(columns) == {"name"}


def test_the_fingerprint_does_not_depend_on_order() -> None:
    assert digest_pairs([("a", 1), ("b", 2)]) == digest_pairs([("b", 2), ("a", 1)])
