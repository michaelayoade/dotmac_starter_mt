"""What a payment can be for. Each purpose is contributed by the module that says
what its money does, to the point ``payments.purposes``; two owners of one code
stop the app at its start."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from dotmac_kernel.contributions import active_contributions

PURPOSES_POINT: Final = "payments.purposes"


@dataclass(frozen=True, slots=True)
class Purpose:
    code: str
    label: str
    #: True: it pays one document. False: it must not. None: no rule of this kind.
    needs_document: bool | None = None
    #: ``check(db, scope, amount)`` answers "" for yes, else why not. Asked when
    #: the payment is asked for and again when the money is there.
    check: Callable[..., str] | None = None
    #: What the money does, inside the owner's shared money command. None: the
    #: money is settled by nobody here.
    settle: Callable[..., Any] | None = None
    #: What undoes it when the money is taken back.
    take_back: Callable[..., Any] | None = None

    def __post_init__(self) -> None:
        # the form the table checks
        if re.fullmatch(r"[A-Z][A-Z0-9_]{2,29}", self.code) is None:
            raise ValueError(f"{self.code!r} is not a purpose code")
        if self.settle is not None and self.take_back is None:
            raise ValueError(f"{self.code}: what settles money must take it back")


def contributed() -> tuple[object, ...]:
    """The purposes of the modules that are installed and on."""
    return active_contributions(PURPOSES_POINT)


def purpose_rule(code: str) -> Purpose | None:
    for entry in contributed():
        if isinstance(entry, Purpose) and entry.code == code:
            return entry
    return None


#: Money asked for before an invoice exists. Nobody here settles it.
PURCHASE_FUNDING: Final = Purpose("PURCHASE_FUNDING", "Purchase funding")
