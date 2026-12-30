"""The order the lines of an entry are written in: one rule, for who writes them
(`roles.with_accounts`) and for who reads them back (`used_accounts`)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from dotmac_kernel.booking import Line

#: A line of this role names its account by the chart code it carries, for a
#: producer whose documents keep codes. It needs no posting rule.
BY_CODE: Final = "account_code"


def written_order(lines: Iterable[Line]) -> tuple[list[Line], list[Line]]:
    """(those that name their account, by its id or its code; those whose role
    chooses it), each in the order they came. The second stand after the first,
    and tax that is netted to one line stands last of all."""
    named: list[Line] = []
    by_role: list[Line] = []
    for line in lines:
        names_it = line.account_id is not None or line.role == BY_CODE
        (named if names_it else by_role).append(line)
    return named, by_role


__all__ = ["BY_CODE", "written_order"]
