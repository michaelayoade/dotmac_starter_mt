"""The visitor door's pages, as open pages the kernel counts and bounds.

The door answers a refusal itself, and sets its own cache headers, so that a
shut door is answered as a missing page. These are the outer limits for one
client address, whatever is asked. What one chat or one kind of question may
take is the answering module's own, and lower.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.open_pages import OpenPage

from dotmac_integration.visitors import MAX_FILE_BODY, PREFIX

_WHY: Final = "A visitor of the organisation's website, who has no account"
#: ``(tries, seconds)`` from one address.
SCRIPT_PER_ADDRESS: Final = (600, 60)
READS_PER_ADDRESS: Final = (600, 60)
SENDS_PER_ADDRESS: Final = (120, 60)

VISITOR_PAGES: Final = (
    OpenPage(
        "GET",
        PREFIX + "/{connection_id}/widget.js",
        _WHY,
        per_address=SCRIPT_PER_ADDRESS,
        personal=False,
        route_answers=True,
    ),
    OpenPage(
        "GET",
        PREFIX + "/{connection_id}/{action}",
        _WHY,
        per_address=READS_PER_ADDRESS,
        form="visitor_key",
        personal=False,
        route_answers=True,
    ),
    OpenPage(
        "POST",
        PREFIX + "/{connection_id}/{action}",
        _WHY,
        per_address=SENDS_PER_ADDRESS,
        max_bytes=MAX_FILE_BODY,
        form="visitor_key",
        personal=False,
        route_answers=True,
    ),
)

__all__ = ["VISITOR_PAGES"]
