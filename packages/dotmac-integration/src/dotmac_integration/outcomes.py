"""What a failed attempt means: try again, stop, or ask a person.

Every failure of every connector is one of the three, with a code from a fixed
list that a page can show. Stop and ask a person pause that one list.

The engine decides from what it saw. A connector may say more: see
``StatesOutcome`` and ``OutcomeFinder`` in :mod:`dotmac_integration.spi`.
"""

from __future__ import annotations

from typing import Final

from dotmac_integration.poll_schedule import classify_poll_failure
from dotmac_integration.polling import PollConnectorRaised
from dotmac_integration.spi import ASK_PERSON, OUTCOME_CODES, STOP, TRY_AGAIN

PAUSING: Final = (STOP, ASK_PERSON)

_BY_CODE: Final = {
    code: name for name, codes in OUTCOME_CODES.items() for code in codes
}


def poll_outcome(error: BaseException) -> tuple[str, str]:
    """``(outcome, code)`` of one failed poll."""
    if isinstance(error, PollConnectorRaised):
        stated = error.engine_outcome
        if (
            isinstance(stated, tuple)
            and len(stated) == 2
            and isinstance(stated[0], str)
            and stated[1] in OUTCOME_CODES.get(stated[0], ())
        ):
            return stated[0], stated[1]
    code = classify_poll_failure(error)
    return _BY_CODE.get(code, TRY_AGAIN), code


__all__ = ["ASK_PERSON", "PAUSING", "STOP", "TRY_AGAIN", "poll_outcome"]
