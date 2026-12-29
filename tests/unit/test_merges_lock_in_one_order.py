"""Two merges in opposite directions lock the same rows in the same order. Not
run."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from dotmac_kernel import record_actions
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.screens import manifest  # noqa: F401  (wires the actions)


@dataclass(frozen=True)
class _Command:
    module: Any
    find: Any
    rule: Any = None
    loads: bool = False


class _Record:
    __tablename__ = "records"


def _locked(pressed, into) -> set:
    command = _Command(
        SimpleNamespace(money_tables=()), lambda *a: {_Record: [pressed]}
    )
    own = SimpleNamespace(also_locks=("into",), run=None)
    wrapped = record_actions._by_its_function(
        None, _Record, command, own, pressed, None, "", None, {"into": str(into)}
    )
    return set(wrapped.find(None, uuid4(), None)[_Record])


def test_each_direction_names_both_rows_before_locking() -> None:
    one, other = uuid4(), uuid4()
    assert _locked(one, other) == _locked(other, one) == {one, other}


def test_the_ticket_merge_names_the_other_ticket() -> None:
    assert record_actions._OWN[(TenantTicket, "merge")].also_locks == ("into",)
