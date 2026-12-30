"""How often the visitor door may be used, as values.

Counted by the kernel's shared counter of open pages, which the door hands in
(``VisitorCall.count``); nothing is counted here. The values are plain, so a
declaration of open pages can take them as they are.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from dotmac_kernel.settings_resolver import SettingSpec
from sqlalchemy.orm import Session

from dotmac_inbox.webchat import ports, settings


@dataclass(frozen=True, slots=True)
class Limit:
    #: ``{address}`` is the client's address, ``{about}`` what is counted.
    name: str
    tries: SettingSpec[Any]
    seconds: int


NEW_CHATS: Final = Limit("new:{address}", settings.NEW_PER_HOUR, 3600)
CHAT_MESSAGES: Final = Limit("chat:{about}", settings.PER_MINUTE, 60)
ADDRESS_MESSAGES: Final = Limit("say:{address}", settings.ADDRESS_PER_MINUTE, 60)
READS_IN_CHAT: Final = Limit("read:{about}", settings.READS_PER_MINUTE, 60)
READS_FROM: Final = Limit("read:{address}", settings.ADDRESS_READS_PER_MINUTE, 60)
NEW_IN_ALL: Final = Limit("new:all", settings.TOTAL_NEW_PER_HOUR, 3600)
CODES_IN_ALL: Final = Limit("code:all", settings.TOTAL_CODES_PER_HOUR, 3600)
CODES_FROM: Final = Limit("code:{address}", settings.CODES_PER_HOUR, 3600)
CODES_IN_CHAT: Final = Limit("code:chat:{about}", settings.CODES_PER_HOUR, 3600)
CODES_TO: Final = Limit("code:to:{about}", settings.CODES_PER_HOUR, 3600)


def take(db: Session, call: Any, limit: Limit, about: object = "") -> None:
    """Count one use; refused once over. ``about`` must hold nothing a visitor
    typed, only our own id or a digest."""
    name = limit.name.replace("{about}", str(about))
    tries = int(settings.chosen(db, call.tenant_id, limit.tries))
    if call.count(name, tries, limit.seconds):
        raise ports.door().VisitorRefused(429, "too_many")
