"""The choices of web chat. Each limit has a floor and a ceiling."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy.orm import Session

DOMAIN = SettingDomain("inbox")


def _number(
    key: str, label: str, default: int, low: int, high: int
) -> SettingSpec[Any]:
    return SettingSpec(
        domain=DOMAIN,
        key=f"web_chat_{key}",
        value_type=SettingValueType("integer"),
        default=default,
        min_value=low,
        max_value=high,
        label=label,
        description=label,
    )


def _switch(key: str, label: str) -> SettingSpec[Any]:
    return SettingSpec(
        domain=DOMAIN,
        key=f"web_chat_{key}",
        value_type=SettingValueType("boolean"),
        default=False,
        label=label,
        description=label,
    )


def _words(key: str, label: str, default: str) -> SettingSpec[Any]:
    return SettingSpec(
        domain=DOMAIN,
        key=f"web_chat_{key}",
        value_type=SettingValueType("string"),
        default=default,
        label=label,
        description=label,
    )


NEW_PER_HOUR = _number(
    "new_per_hour", "New chats from one address each hour", 5, 1, 200
)
PER_MINUTE = _number("per_minute", "Messages in one chat each minute", 10, 1, 60)
ADDRESS_PER_MINUTE = _number(
    "address_per_minute", "Messages from one address each minute", 30, 1, 300
)
MAX_CHARACTERS = _number(
    "max_characters", "Characters in one message", 2000, 100, 10000
)
CODES_PER_HOUR = _number("codes_per_hour", "Codes sent each hour", 5, 1, 20)
CODE_MINUTES = _number("code_minutes", "Minutes a code works", 10, 1, 30)
CODE_TRIES = _number("code_tries", "Tries a code takes", 5, 1, 10)
KEY_DAYS = _number("key_days", "Days an unused chat can be taken up again", 30, 1, 365)
KEEP_UNLINKED_DAYS = _number(
    "keep_unlinked_days", "Days a chat nobody was linked to is kept", 30, 1, 3650
)
MAIL_AFTER_MINUTES = _number(
    "mail_after_minutes",
    "Minutes away before an answer goes to their confirmed e-mail",
    5,
    1,
    1440,
)
READS_PER_MINUTE = _number(
    "reads_per_minute", "Times one chat is read each minute", 30, 15, 120
)
ADDRESS_READS_PER_MINUTE = _number(
    "address_reads_per_minute",
    "Chat reads from one address each minute",
    600,
    60,
    3000,
)
FULL_NAMES = _switch("full_names", "Full names allowed in web chat")
CLOSED_KEY_DAYS = _number(
    "closed_key_days", "Days a finished chat can still be opened", 2, 1, 30
)
TOTAL_NEW_PER_HOUR = _number(
    "total_new_per_hour", "New chats each hour, all addresses", 100, 1, 10000
)
TOTAL_CODES_PER_HOUR = _number(
    "total_codes_per_hour", "Codes sent each hour, all chats", 50, 1, 1000
)
CODE_WRONG_TOTAL = _number(
    "code_wrong_total", "Wrong codes before a chat takes no more", 10, 1, 20
)
FILES = _switch("files", "Visitors may send files")
PHONE_CODES = _switch("phone_codes", "A phone number may be confirmed by text message")
CALENDAR = _words("calendar", "Calendar of the hours somebody is there", "always")
TITLE = _words("title", "Title of the chat window", "Chat with us")
AWAY_TEXT = _words(
    "away_text",
    "Said outside those hours",
    "We are away. Your message is here when we are back:",
)
TEAM_NAME = _words(
    "team_name", "Name shown where no other name is chosen", "Support team"
)

QUEUE_PLACE: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="web_chat_queue_place",
    value_type=SettingValueType("boolean"),
    default=True,
    label="A waiting visitor sees their place in the queue",
    description="A waiting visitor sees their place in the queue",
)

ALL = (
    NEW_PER_HOUR,
    PER_MINUTE,
    ADDRESS_PER_MINUTE,
    MAX_CHARACTERS,
    CODES_PER_HOUR,
    CODE_MINUTES,
    CODE_TRIES,
    KEY_DAYS,
    KEEP_UNLINKED_DAYS,
    MAIL_AFTER_MINUTES,
    READS_PER_MINUTE,
    ADDRESS_READS_PER_MINUTE,
    FULL_NAMES,
    CLOSED_KEY_DAYS,
    TOTAL_NEW_PER_HOUR,
    TOTAL_CODES_PER_HOUR,
    CODE_WRONG_TOTAL,
    FILES,
    PHONE_CODES,
    CALENDAR,
    TITLE,
    AWAY_TEXT,
    TEAM_NAME,
    QUEUE_PLACE,
)
#: How much, how often and how long a code works: shown apart from the rest.
LIMITS = (
    NEW_PER_HOUR,
    PER_MINUTE,
    ADDRESS_PER_MINUTE,
    MAX_CHARACTERS,
    CODES_PER_HOUR,
    CODE_MINUTES,
    CODE_TRIES,
    READS_PER_MINUTE,
    ADDRESS_READS_PER_MINUTE,
    TOTAL_NEW_PER_HOUR,
    TOTAL_CODES_PER_HOUR,
    CODE_WRONG_TOTAL,
)
register_specs(list(ALL))


def chosen(db: Session, tenant_id: object, spec: SettingSpec[Any]) -> Any:
    return resolve(db, spec, tenant_id=tenant_id)
