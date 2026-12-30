"""Campaigns' choices per company."""

from dataclasses import replace
from typing import Any, Final

from dotmac_kernel import channels
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    get_spec,
    register_specs,
    resolve,
)


def _days(key: str, default: int, label: str) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain("campaigns"),
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        label=label,
        description=label,
    )


UNKNOWN_DAYS: Final = _days(
    "unknown_days", 14, "Days before unknown messages are left (0: never)"
)
REPORT_DAYS: Final = _days(
    "report_days",
    14,
    "Days a later report of a sent message is still taken (0: none)",
)
EVIDENCE_DAYS: Final = _days("evidence_days", 730, "Days a campaign's record is kept")
ADDRESS_DAYS: Final = _days("address_days", 365, "Days the addresses are kept")
REPLY_DAYS: Final = _days(
    "reply_counts_days",
    30,
    "Days a reply still counts for the mailing it answers (0: never)",
)
SERIES_MESSAGES: Final = SettingSpec(
    domain=SettingDomain("campaigns"),
    key="series_messages",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=1,
    max_value=10,
    label="Most messages in one mailing, the first counted",
    description="1: no later messages can be added.",
)
#: Where an answer to a campaign e-mail goes. Empty: to the sender.
REPLY_TO: Final = SettingSpec(
    domain=SettingDomain("campaigns"),
    key="reply_to",
    value_type=SettingValueType("string"),
    default="",
    label="Answers go to",
    description="Where an answer to a campaign e-mail goes.",
)
DATE_LATE_DAYS: Final = _days(
    "date_late_days", 2, "Days a message for a person's date may still go late"
)
DATE_DAILY_LIMIT: Final = _days(
    "date_daily_limit", 200, "Most messages a day for one campaign on people's dates"
)


FAIL_AFTER: Final = _days(
    "fail_after",
    20,
    "Messages refused, with none accepted, after which a campaign stops as failed",
)


#: A person signs up for news on a public form; off until switched on.
def _needs_address_and_sender(db: Any, tenant_id: Any, value: object) -> None:
    if not value:
        return
    if not app_address(db, tenant_id):
        raise ValueError(
            "set the application's address first: the message holds a link to it"
        )
    # the very choice the sending makes; where nothing can say, it is a no
    if not channels.would_send(db, tenant_id, "email", "notice"):
        raise ValueError("set up an e-mail connection and switch it on first")


NEWS_SIGNUP: Final = SettingSpec(
    domain=SettingDomain("campaigns"),
    key="news_signup",
    value_type=SettingValueType("boolean"),
    default=False,
    write_check=_needs_address_and_sender,
    label="News sign-up on public forms",
    description="A visitor who signs up gets one message with a link, and is "
    "written to only after pressing it.",
)
NEWS_ASKS_A_VISITOR: Final = _days(
    "news_asks_a_visitor", 3, "Most sign-up messages a day from one visitor"
)
NEWS_ASKS_A_DAY: Final = _days(
    "news_asks_a_day", 50, "Most sign-up messages a day in all"
)
#: How long the sign-up's link lasts: the setting the kernel makes for it.
_LINK_DAYS: Final = (SettingDomain.auth, "access_link_campaigns_forms_news_days")


def _not_shorter_than_the_link(db: Any, tenant_id: Any, value: object) -> None:
    try:
        spec = get_spec(*_LINK_DAYS)
    except KeyError:  # no public sign-up form in this application: no link
        return
    lasts = int(resolve(db, spec, tenant_id=tenant_id))
    if int(str(value)) < lasts:
        raise ValueError(
            f"the sign-up link lasts {lasts} days: keep a sign-up at least as long"
        )


NEWS_KEEP_DAYS: Final = replace(
    _days(
        "news_keep_days",
        31,
        "Days a sign-up nobody confirmed is kept (always more than the days "
        "before an address is asked again)",
    ),
    write_check=_not_shorter_than_the_link,
)


def _a_day(db: object, tenant_id: object, value: object) -> None:
    if value not in ("feb28", "mar1"):
        raise ValueError("feb28 or mar1")


LEAP_DAY: Final = SettingSpec(
    domain=SettingDomain("campaigns"),
    key="leap_day",
    value_type=SettingValueType("string"),
    default="feb28",
    write_check=_a_day,
    label="29 February in other years",
    description="feb28 or mar1.",
)
#: Whom a lead counts for when it was contacted more than once.
COUNT_BY: Final = SettingSpec(
    domain=SettingDomain("campaigns"),
    key="count_by",
    value_type=SettingValueType("string"),
    default="first",
    label="Count a lead for the campaign of its first or last contact",
    description="first or last.",
    allowed={"first", "last"},
)
MAILING_APPROVAL: Final = SettingSpec(
    domain=SettingDomain("campaigns"),
    key="mailing_needs_approval",
    value_type=SettingValueType("boolean"),
    default=False,
    label="A mailing waits for approval before it is sent",
    description="Off: whoever may plan a mailing sends it. On: needs the "
    "Approvals module; without it a mailing is refused.",
)
SPECS: Final = (
    MAILING_APPROVAL,
    EVIDENCE_DAYS,
    REPORT_DAYS,
    ADDRESS_DAYS,
    REPLY_TO,
    REPLY_DAYS,
    SERIES_MESSAGES,
    DATE_LATE_DAYS,
    DATE_DAILY_LIMIT,
    LEAP_DAY,
    FAIL_AFTER,
    COUNT_BY,
    UNKNOWN_DAYS,
    NEWS_SIGNUP,
    NEWS_ASKS_A_VISITOR,
    NEWS_ASKS_A_DAY,
    NEWS_KEEP_DAYS,
)
register_specs(list(SPECS))

__all__ = [
    "ADDRESS_DAYS",
    "COUNT_BY",
    "DATE_DAILY_LIMIT",
    "DATE_LATE_DAYS",
    "EVIDENCE_DAYS",
    "FAIL_AFTER",
    "LEAP_DAY",
    "MAILING_APPROVAL",
    "NEWS_ASKS_A_DAY",
    "NEWS_ASKS_A_VISITOR",
    "NEWS_KEEP_DAYS",
    "NEWS_SIGNUP",
    "REPLY_DAYS",
    "REPLY_TO",
    "REPORT_DAYS",
    "SERIES_MESSAGES",
    "SPECS",
    "UNKNOWN_DAYS",
]
