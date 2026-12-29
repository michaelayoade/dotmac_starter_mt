"""What an organisation may choose about its tax work. Declared with the module:
the manifest imports this file, which registers the specs."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("tax")

RETURN_SECOND_PERSON: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="return_second_person",
    value_type=SettingValueType.boolean,
    default=False,
    label="Somebody else must approve a tax return",
    description="A return is approved only by another person than who prepared it.",
)
RETURN_NEEDS_APPROVAL: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="return_needs_approval",
    value_type=SettingValueType.boolean,
    default=False,
    label="A tax return is approved before it is filed",
    description="When off, whoever prepared a return may file it.",
)
MONTH_RETURN: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="month_return",
    value_type=SettingValueType.string,
    default="warn",
    label="A tax return not filed at month close",
    description="nothing, warn, or block: the month does not close without it.",
    allowed={"nothing", "warn", "block"},
)


def _filed_here(db: Any, tenant_id: UUID | None, value: object) -> None:
    from dotmac_tax.sent import check_filed_here

    check_filed_here(db, tenant_id, value)


def _a_day_or_nothing(value: object) -> None:
    if value and date.fromisoformat(str(value)).day != 1:
        raise ValueError("the first day of a month, or empty")


def _handover_day(db: Any, tenant_id: UUID | None, value: object) -> None:
    from dotmac_tax.sent import check_handover_day

    check_handover_day(db, tenant_id, value)


RETURNS_FILED_HERE: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="returns_filed_here",
    value_type=SettingValueType.boolean,
    default=True,
    label="Tax returns are filed here",
    description=(
        "Off where the accounting application files them: VAT goes there with "
        "the daily totals."
    ),
    write_check=_filed_here,
)
RETURNS_FILED_FROM: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="returns_filed_from",
    value_type=SettingValueType.string,
    default="",
    label="VAT is handed over from this day",
    description=(
        "Year-month-day, the first of a month; set it in both applications. "
        "Periods before it are filed by the application that sends the VAT, "
        "from it on by the accounting application."
    ),
    validator=_a_day_or_nothing,
    write_check=_handover_day,
)


def _any_day_or_nothing(value: object) -> None:
    if value:
        date.fromisoformat(str(value))


def _own_filed(db: Any, tenant_id: UUID | None, value: object) -> None:
    from dotmac_tax.sent import check_own_filed

    check_own_filed(db, tenant_id, value)


OWN_VAT_FILED_UNTIL: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="own_vat_filed_elsewhere_until",
    value_type=SettingValueType.string,
    default="",
    label="Own VAT recorded up to this day was filed by the sending application",
    description=(
        "Year-month-day, at the latest the last day of a return period that is "
        "over. For the accounting application's own VAT dated before the "
        "hand-over day, after it has been added to a return filed there."
    ),
    validator=_any_day_or_nothing,
    write_check=_own_filed,
)


def _plain_amount(value: object) -> None:
    """Words would fail every supplier bill; "Infinity" would end the check."""
    if re.fullmatch(r"\d{1,12}(\.\d{1,4})?", str(value)) is None:
        raise ValueError("a plain amount, not negative, like 1.00")


CHARGED_OVER: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="charged_over",
    value_type=SettingValueType.string,
    default="1.00",
    label="How far a supplier's tax may exceed its rate",
    description="Above this on one line, the tax is refused when booked.",
    validator=_plain_amount,
)
TREATMENT_PROOF_REQUIRED: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="treatment_proof_required",
    value_type=SettingValueType.boolean,
    default=True,
    label="A customer's tax treatment needs its proof on file",
    description="On: until a file is added, the customer is taxed as usual.",
)
TREATMENT_WARNING_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="treatment_warning_days",
    value_type=SettingValueType.integer,
    default=30,
    min_value=0,
    max_value=365,
    label="Days before a customer's tax treatment ends to tell of it",
)
TREATMENT_TELL_CUSTOMER: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="treatment_tell_customer",
    value_type=SettingValueType.boolean,
    default=True,
    label="Tell the customer too",
)
EXEMPT_WITHOUT_TAX: Final[SettingSpec[bool]] = SettingSpec(
    domain=DOMAIN,
    key="exempt_price_without_tax",
    value_type=SettingValueType.boolean,
    default=True,
    label="Exempt customers pay the price without tax",
    description="For prices that include tax. Off: they pay the same price.",
)
#: The on/off settings of the page.
SPECS: Final = (RETURN_SECOND_PERSON, RETURN_NEEDS_APPROVAL)
TREATMENT_SPECS: Final = (
    TREATMENT_PROOF_REQUIRED,
    EXEMPT_WITHOUT_TAX,
    TREATMENT_TELL_CUSTOMER,
)

register_specs(
    [
        *SPECS,
        *TREATMENT_SPECS,
        TREATMENT_WARNING_DAYS,
        MONTH_RETURN,
        CHARGED_OVER,
        RETURNS_FILED_HERE,
        RETURNS_FILED_FROM,
        OWN_VAT_FILED_UNTIL,
    ]
)
