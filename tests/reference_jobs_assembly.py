"""The reference assembly, with the ticket ports an application would install.

The reference application wires none, so a runner started from `app.assembly`
alone cannot remove a deleted ticket.
"""

from __future__ import annotations

import sys
from pathlib import Path

from dotmac_ticketing.contracts import NO_GUARD
from dotmac_ticketing.ports import TicketingPorts, install_ticketing_ports
from dotmac_ticketing.screens.files import StoredTicketFiles

from app.assembly import assembly

sys.path.append(
    str(Path(__file__).resolve().parents[1] / "packages/dotmac-ticketing/tests")
)
from ticketing_reference import KernelPeople, KernelRecorder

install_ticketing_ports(
    TicketingPorts(
        people=KernelPeople(),
        recorder=KernelRecorder(),
        guard=NO_GUARD,
        next_number=lambda db, scope, key: f"R-{key[:12]}",
        files=StoredTicketFiles(),
    )
)

__all__ = ["assembly"]
