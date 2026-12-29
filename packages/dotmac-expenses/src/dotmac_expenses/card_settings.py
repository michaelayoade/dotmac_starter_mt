"""The settings of company cards. Read only where there are cards."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

from dotmac_expenses.money_settings import SETTINGS_DOMAIN


#: Card money nobody has explained yet. A card can't be put in use without it
#: where there are books.
def _own_account(db: Any, tenant_id: UUID | None, value: object) -> None:
    from dotmac_expenses.cards import waiting_refusal  # it reads these settings

    if tenant_id is not None and value:
        if why := waiting_refusal(db, tenant_id, str(value).strip()):
            raise ValueError(why)


CARD_WAITING_ACCOUNT: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_waiting_account_id",
    value_type=SettingValueType("string"),
    default="",
    label="Card spending to explain",
    description="The id of a ledger account. It is never revalued: what comes in "
    "in a card's currency is cleared in the company's.",
    write_check=_own_account,
)
CARD_RATE_ACCOUNT: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_rate_account_id",
    value_type=SettingValueType("string"),
    default="",
    label="Exchange difference on card money back",
    description="The id of a ledger account.",
)
CARD_EXPLAIN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_explain_days",
    value_type=SettingValueType.integer,
    default=14,
    min_value=0,
    max_value=365,
    label="Days to explain a card line",
    description="After them the line waits for the card manager.",
)
SAME_AMOUNT_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_same_amount_days",
    value_type=SettingValueType.integer,
    default=3,
    min_value=0,
    max_value=90,
    label="Same amount again within days",
    description="The same person claiming the same amount. 0: not looked at.",
)
SAME_AMOUNT: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_same_amount",
    value_type=SettingValueType.string,
    default="warn",
    label="Same amount again",
    description="warn: said on the line. refuse: not accepted.",
    allowed={"warn", "refuse"},
)
MONTH_CARD_LINES: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="month_card_lines",
    value_type=SettingValueType.string,
    default="warn",
    label="A card line not explained at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)
#: The link's switch, registered here so that it has a setting also where the
#: link is not loaded.
CARD_BANK_FEED: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_lines_from_banking",
    value_type=SettingValueType.boolean,
    default=False,
    label="Card statement lines come from banking",
    description="Each line brought in books money on the card's waiting account.",
)
CARD_HOLDER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_holder_days",
    value_type=SettingValueType.integer,
    default=3,
    min_value=0,
    max_value=365,
    label="Days before a line waits for its holder",
    description="A line to explain or to prove then shows under What waits for me.",
)
CARD_CATEGORIES: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="card_categories",
    value_type=SettingValueType.string,
    default="",
    label="Categories a company card may be used for",
    description="Category codes separated by commas. Empty: every category.",
)
MONTH_CARD_LATE: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="month_card_late",
    value_type=SettingValueType.string,
    default="warn",
    label="A card line booked in a later month",
    description="nothing or warn. It is booked, so it never holds a month open.",
    allowed={"nothing", "warn"},
)
register_specs(
    [
        CARD_HOLDER_DAYS,
        CARD_CATEGORIES,
        MONTH_CARD_LATE,
        CARD_BANK_FEED,
        CARD_WAITING_ACCOUNT,
        CARD_RATE_ACCOUNT,
        CARD_EXPLAIN_DAYS,
        SAME_AMOUNT_DAYS,
        SAME_AMOUNT,
        MONTH_CARD_LINES,
    ]
)
