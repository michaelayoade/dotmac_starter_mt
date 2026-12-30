"""How long a test waits for a whole application to start: one value for all.

It only tells an application that hangs from one that is slow. How fast a start
has to be is asked nowhere here, so no test goes red for a slow machine.
"""

from __future__ import annotations

from typing import Final

#: On 30 December a hosted machine was still composing the reference application,
#: with its coverage measured, 75 seconds after its start (run 52635878537).
APPLICATION_START_SECONDS: Final = 300
