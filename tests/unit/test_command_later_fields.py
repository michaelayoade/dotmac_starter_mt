"""A field added to a command's value later leaves an older key answering the
same: it is left out of the fingerprint while at its default.

Written, not run.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import ClassVar

from dotmac_kernel import commands


@dataclass(frozen=True)
class _Old:
    amount: int


@dataclass(frozen=True)
class _New:
    amount: int
    how: str = ""
    at_default_left_out: ClassVar[tuple[str, ...]] = ("how",)


def test_a_later_field_at_its_default_changes_nothing() -> None:
    ctx = SimpleNamespace(actor_id="somebody")

    def said(value: object) -> str:
        return commands._fingerprint(None, value, ctx)  # type: ignore[arg-type]

    assert said(_New(4000)) == said(_Old(4000))
    assert said(_New(4000, "bank_took")) != said(_Old(4000))
