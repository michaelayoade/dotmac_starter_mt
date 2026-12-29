"""Where other modules add to the inbox."""

from __future__ import annotations

from typing import Final

#: A module that makes something out of a conversation (a ticket, a lead) says
#: how to tell: a ``Partner`` whose target answers
#: ``made(db, tenant_id, conversation_id, since) -> bool``; ``since`` empty: ever.
#: Only modules that are on are asked.
MADE_POINT: Final = "inbox.made_from_conversation"

__all__ = ["MADE_POINT"]
