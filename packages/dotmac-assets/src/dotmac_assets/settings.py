"""The settings of the assets module."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import select

SETTINGS_DOMAIN: Final = SettingDomain("assets")


def _second_person(key: str, label: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=SETTINGS_DOMAIN,
        key=key,
        value_type=SettingValueType("boolean"),
        # No compulsory second person: an organisation may switch it on.
        default=False,
        label=label,
        description="On: the person who made it can't do this step.",
    )


SECOND_PERSON_DISPOSAL: Final = _second_person(
    "second_person.disposal", "Another person approves a disposal"
)
SECOND_PERSON_WRITE_OFF: Final = _second_person(
    "second_person.write_off", "Another person books the monthly write-off"
)


# about whom the vehicle is for, not who made the booking
SECOND_PERSON_BOOKING: Final = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="second_person.vehicle_booking",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Somebody else approves a vehicle booking",
    description="On: the person the vehicle is booked for can't approve it.",
)


def _while(key: str, default: bool, label: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=SETTINGS_DOMAIN,
        key=f"write_off.while_{key}",
        value_type=SettingValueType("boolean"),
        default=default,
        label=label,
        description="An asset in use is always written off.",
    )


# A thing that stands still goes on losing value.
WRITE_OFF_IN_STORE: Final = _while("in_store", True, "Write off while in store")
WRITE_OFF_FAULTY: Final = _while("faulty", True, "Write off while faulty")
WRITE_OFF_UNDER_REPAIR: Final = _while(
    "under_repair", True, "Write off while in repair"
)
WRITE_OFF_OUT_OF_SERVICE: Final = _while(
    "out_of_service", True, "Write off while out of service"
)
#: By the state it is the choice for.
WRITE_OFF_WHILE: Final = {
    "in_store": WRITE_OFF_IN_STORE,
    "faulty": WRITE_OFF_FAULTY,
    "under_repair": WRITE_OFF_UNDER_REPAIR,
    "out_of_service": WRITE_OFF_OUT_OF_SERVICE,
}


def _text(key: str, default: str, label: str, description: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SETTINGS_DOMAIN,
        key=key,
        value_type=SettingValueType("string"),
        default=default,
        label=label,
        description=description,
    )


DISPOSAL_BANK_ACCOUNT: Final = _text(
    "disposal.bank_account_id",
    "",
    "Account that receives sale money paid in",
    "The id of a ledger account.",
)
DISPOSAL_OWED_ACCOUNT: Final = _text(
    "disposal.owed_account_id",
    "",
    "Account for sale money still owed to us",
    "The id of a ledger account.",
)
PAPER_REMINDER_DAYS: Final = _text(
    "vehicle_paper.reminder_days",
    "30,14,7",
    "Days before a vehicle paper ends to remind",
    "Whole numbers, separated by commas.",
)

SERVICE_REMINDER_DAYS: Final = _text(
    "vehicle_service.reminder_days",
    "14,7,1",
    "Days before a vehicle's next service to remind",
    "Whole numbers, separated by commas.",
)

DISPOSAL_SALE_ACCOUNT: Final = _text(
    "disposal.sale_account_id",
    "",
    "Account a sold asset's invoice books to",
    "The id of a ledger account used for nothing else. The sale's invoice or cash "
    "sale carries its VAT.",
)

DISPOSAL_SALE_TAX: Final = _text(
    "disposal.sale_tax_category",
    "",
    "Tax category on asset sales",
    "Empty: chosen at each sale.",
)

LEAVING_MONTH: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="write_off.leaving_month",
    value_type=SettingValueType("string"),
    default="days",
    label="Write-off for the month an asset leaves",
    description="days: up to the day it leaves. month: the whole month. none.",
    allowed={"days", "month", "none"},
)

AUTOMATIC_WRITE_OFF: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="write_off.automatic",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Write off each month by itself",
    description="On: the month that ended is prepared and booked, once.",
)

TRACKING_ON: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="tracking.read_positions",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Read vehicle positions from the tracking connection",
    description="Off: nothing is asked and nothing new is kept.",
)
TRACKING_OUTSIDE_HOURS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="tracking.outside_working_hours",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Keep positions from outside working hours",
    description="Off: they are neither kept nor shown.",
)
TRACKING_KEEP_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="tracking.keep_days",
    value_type=SettingValueType("integer"),
    default=30,
    label="Days vehicle positions are kept",
    description="Older positions are deleted.",
    min_value=1,
    max_value=3650,
)
TRACKING_STOP_MINUTES: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="tracking.trip_ends_after_minutes",
    value_type=SettingValueType("integer"),
    default=5,
    label="Minutes standing that end a trip",
    description="A vehicle that stands this long has ended its trip.",
    min_value=1,
    max_value=240,
)

MOST_MONTHS_BACK: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="write_off.most_months_back",
    value_type=SettingValueType("integer"),
    default=12,
    label="Months back an asset may be put in use",
    description="0: this month only. Older: record it as an asset that was running "
    "before.",
    min_value=0,
    max_value=1200,
)

PROOF_NEEDED: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="proof_needed",
    value_type=SettingValueType("boolean"),
    default=True,
    label="A value change needs a file or a reference",
    description="On: a cost typed by hand and a value assessment say their proof.",
)


def _nothing_on_the_books(db: Any, tenant_id: UUID | None, value: object) -> None:
    """Values go off only while no asset has one on the books; checked at the
    saving, so no road to the setting passes it."""
    if value:
        return
    from dotmac_assets.models import AssetBook, AssetDisposal  # they read settings

    waiting = select(AssetDisposal.id).where(
        AssetDisposal.status == "approved", AssetDisposal.disposed_on.is_(None)
    )
    if tenant_id is not None:
        waiting = waiting.where(AssetDisposal.tenant_id == tenant_id)
    if db.scalar(waiting.limit(1)) is not None:
        raise ValueError("book or cancel the approved disposals first")
    query = select(AssetBook.id).where(AssetBook.status == "active")
    if tenant_id is not None:
        query = query.where(AssetBook.tenant_id == tenant_id)
    if db.scalar(query.limit(1)) is not None:
        raise ValueError("dispose of the assets that have a value on the books first")


#: Off: assets are kept as things only. No cost, write-off or assessment.
VALUES_ON: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="values.on",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Keep the value of assets",
    description="Off: no cost is recorded and nothing is written off.",
    write_check=_nothing_on_the_books,
)


def values_on(db: Any, tenant_id: UUID) -> bool:
    return bool(resolve(db, VALUES_ON, tenant_id=tenant_id))


def values_kept(ctx: Any) -> bool:
    """For what is offered only where values are kept."""
    return values_on(ctx.db, ctx.tenant_id)


register_specs(
    [
        VALUES_ON,
        PROOF_NEEDED,
        TRACKING_ON,
        TRACKING_OUTSIDE_HOURS,
        TRACKING_KEEP_DAYS,
        TRACKING_STOP_MINUTES,
        AUTOMATIC_WRITE_OFF,
        SECOND_PERSON_DISPOSAL,
        SECOND_PERSON_WRITE_OFF,
        SECOND_PERSON_BOOKING,
        *WRITE_OFF_WHILE.values(),
        DISPOSAL_BANK_ACCOUNT,
        DISPOSAL_OWED_ACCOUNT,
        DISPOSAL_SALE_ACCOUNT,
        DISPOSAL_SALE_TAX,
        LEAVING_MONTH,
        MOST_MONTHS_BACK,
        PAPER_REMINDER_DAYS,
        SERVICE_REMINDER_DAYS,
    ]
)
