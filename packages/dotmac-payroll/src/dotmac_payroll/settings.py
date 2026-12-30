"""What a company chooses about pay. Rates and bands are dated records."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("payroll")


def _spec(
    key: str, kind: SettingValueType, default: object, label: str, **more: object
) -> SettingSpec:  # type: ignore[type-arg]
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=kind,
        default=default,
        label=label,
        description=label,
        **more,  # type: ignore[arg-type]
    )


SECOND_PERSON: Final = _spec(
    "second_person",
    SettingValueType.boolean,
    False,
    "Somebody else approves a salary run",
)
ABSENT_UNPAID: Final = _spec(
    "absent_days_unpaid",
    SettingValueType.boolean,
    False,
    "Days confirmed as absent are not paid",
)
OWN_FIGURES_ELSE: Final = _spec(
    "month_figures_somebody_else_confirms",
    SettingValueType.boolean,
    False,
    "Somebody else confirms a person's days and hours",
)
DRAFT_DAY: Final = _spec(
    "draft_run_on_day",
    SettingValueType.integer,
    0,
    "Day of the month its salary run is drafted by itself (0: never)",
    min_value=0,
    max_value=28,
)
OWN_LOAN_MOST: Final = _spec(
    "own_loan_most",
    SettingValueType.integer,
    0,
    "Most a person may owe by loans they ask for themselves (0: nobody asks)",
    min_value=0,
)
OWN_LOAN_MONTHS: Final = _spec(
    "own_loan_months",
    SettingValueType.integer,
    12,
    "Most monthly instalments a person may ask for",
    min_value=1,
    max_value=600,
)
OWN_LOAN_PERCENT: Final = _spec(
    "own_loan_percent",
    SettingValueType.integer,
    0,
    "Interest a year on a loan a person asks for, on what is left (0: none)",
    min_value=0,
    max_value=100,
)
WORKING_DAYS_PAY: Final = _spec(
    "pay_by_working_days",
    SettingValueType.boolean,
    False,
    "Count working days, not calendar days, for a part period",
)
LOAN_LIMIT: Final = _spec(
    "loan_limit_percent",
    SettingValueType.integer,
    33,
    "Most of gross pay that all deductions and instalments together may take",
    min_value=0,
    max_value=100,
)
DIFFERENCE_MONTHS: Final = _spec(
    "difference_months_back",
    SettingValueType.integer,
    12,
    "Months back a change of days is still paid with the next pay (0: never)",
    min_value=0,
    max_value=120,
)
TAKE_BACK: Final = _spec(
    "take_back_changed_days",
    SettingValueType.boolean,
    False,
    "Pay found too high by a later change of days may be taken back, once "
    "somebody approves it",
)
MINUS_MONTHS: Final = _spec(
    "difference_minus_months_back",
    SettingValueType.integer,
    3,
    "Months back pay found too high may still be taken back (0: never)",
    min_value=0,
    max_value=120,
)
TAKE_BACK_INSTALMENTS: Final = _spec(
    "take_back_instalments",
    SettingValueType.integer,
    3,
    "Monthly instalments a take-back of pay is proposed in",
    min_value=1,
    max_value=60,
)
TELL_PAYSLIP: Final = _spec(
    "tell_payslip_ready",
    SettingValueType.boolean,
    True,
    "Tell each person by e-mail when a payslip is ready",
)
MAIL_DAYS: Final = _spec(
    "mail_payslips_days",
    SettingValueType.integer,
    14,
    "Days after posting that a payslip file is still sent by e-mail",
    min_value=1,
    max_value=366,
)
SECOND_ACCOUNT: Final = _spec(
    "second_person_for_pay_account",
    SettingValueType.boolean,
    False,
    "Somebody else approves a changed pay account",
)
PAY_UNUSED_LEAVE: Final = _spec(
    "pay_unused_leave",
    SettingValueType.boolean,
    True,
    "Pay unused leave when someone leaves",
)
LEAVE_DAY_CALENDAR: Final = _spec(
    "leave_day_by_calendar_days",
    SettingValueType.boolean,
    False,
    "Value a day of unused leave by calendar days, not working days",
)
LEAVER_LOANS_TO_NET: Final = _spec(
    "leaver_loans_up_to_net_pay",
    SettingValueType.boolean,
    False,
    "Final pay may take loans up to net pay (never pay being taken back)",
)
DIFFERS_PERCENT: Final = _spec(
    "differs_percent",
    SettingValueType.integer,
    10,
    "Mark net pay that changed by this percent or more",
    min_value=0,
    max_value=1000,
)
NEEDS_TAX_NUMBER: Final = _spec(
    "name_missing_tax_numbers",
    SettingValueType.boolean,
    True,
    "Name on a salary run whoever has no tax number",
)
NEEDS_PENSION_NUMBER: Final = _spec(
    "name_missing_pension_numbers",
    SettingValueType.boolean,
    True,
    "Name on a salary run whoever has no pension number",
)
SPECS: Final = (
    NEEDS_TAX_NUMBER,
    NEEDS_PENSION_NUMBER,
    DIFFERS_PERCENT,
    PAY_UNUSED_LEAVE,
    LEAVE_DAY_CALENDAR,
    LEAVER_LOANS_TO_NET,
    SECOND_PERSON,
    DRAFT_DAY,
    ABSENT_UNPAID,
    OWN_FIGURES_ELSE,
    OWN_LOAN_MOST,
    OWN_LOAN_MONTHS,
    OWN_LOAN_PERCENT,
    WORKING_DAYS_PAY,
    LOAN_LIMIT,
    DIFFERENCE_MONTHS,
    TAKE_BACK,
    MINUS_MONTHS,
    TAKE_BACK_INSTALMENTS,
    TELL_PAYSLIP,
    MAIL_DAYS,
    SECOND_ACCOUNT,
)
register_specs(list(SPECS))
