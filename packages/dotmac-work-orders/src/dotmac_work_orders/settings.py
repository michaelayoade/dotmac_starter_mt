"""Work orders' choices per company."""

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.record_forms import questionnaire_exists
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

SOLD_ITEMS_NEEDING_A_VISIT: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="sold_items_needing_a_visit",
    value_type=SettingValueType("string"),
    default="",
    label="Sold items that need a visit",
    description="Item references, comma between them; selling one drafts a visit.",
)

CLOSE_OPEN_VISITS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="close_open_visits",
    value_type=SettingValueType("string"),
    default="warn",
    label="Visits not finished when a customer is closed",
    description="nothing, warn, or block: not closed while any stands.",
    allowed={"nothing", "warn", "block"},
)


def _known_questionnaire(db: Any, tenant_id: UUID | None, value: object) -> None:
    for part in str(value).split(";"):
        name, _, code = (bit.strip() for bit in part.partition("="))
        if name == "questionnaire" and code and not questionnaire_exists(code):
            raise ValueError(
                f'There is no questionnaire "{code}". Name one there is, or '
                "leave the part out."
            )


def _starting(sort: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SettingDomain("work_orders"),
        key=f"visit_start_{sort}",
        value_type=SettingValueType("string"),
        default="",
        label=label,
        description=(
            "priority=high; minutes=90; photos=2; questionnaire=code of one "
            "there is; skills=a, b; signoff=needed. Any part may be left out."
        ),
        write_check=_known_questionnaire,
    )


#: What a new visit of each sort starts with; the person making it may say else.
STARTING: Final = {
    "installation": _starting("installation", "A new installation visit starts with"),
    "repair": _starting("repair", "A new repair visit starts with"),
    "survey": _starting("survey", "A new survey visit starts with"),
    "other": _starting("other", "Any other new visit starts with"),
}

INSTALLERS_SEE: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="installers_see",
    value_type=SettingValueType("string"),
    default="company",
    label="Which visits an installer sees",
    description="company: all their company's visits; own: only those naming them.",
    allowed={"company", "own"},
)

TECHNICIAN_DAY: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="technician_day",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Technicians order their day and say when they arrive and leave",
    description="Order visits by hand; each Arrived and Left press is kept.",
)

INSTALLERS_SHOW_PHOTOS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="installers_show_photos",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Installers choose which of their photos the customer sees",
    description=(
        "Off: only staff show a visit's photo to the customer. Switching it off "
        "hides nothing already shown; staff stop that on the visit."
    ),
)

CUSTOMERS_CHOOSE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="customers_choose_time",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers choose the time of an installation",
    description="Offered in their portal, from the times somebody is free for.",
)

CUSTOMERS_MOVE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="customers_move_visits",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers move the day of a planned visit",
    description="In their portal, to another time the same person is free.",
)

MOVE_NOTICE_HOURS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="customer_move_notice_hours",
    value_type=SettingValueType("integer"),
    default=24,
    min_value=0,
    label="Hours before a visit after which the customer can't move it",
)

CUSTOMERS_SEE_PROGRESS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="customers_see_progress",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers see who is coming and how far the visit is",
)

OFFER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="offered_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Days ahead offered to customers",
)

PHONE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="contractor_phone_days_before",
    value_type=SettingValueType("integer"),
    default=1,
    label="Days before a visit that a contractor sees the customer's phone",
    description=(
        "Until the visit is closed, and as many days after the planned day. 0: "
        "from the day itself. Also how long after a visit is done its own "
        "technician still reads the messages with the customer."
    ),
)

TRAVEL: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="travel_between_visits",
    value_type=SettingValueType("string"),
    default="off",
    allowed={"off", "fixed", "distance"},
    label="Travel time between a technician's visits of a day",
    description=(
        "fixed: the same minutes each time. distance: the straight line between "
        "the two addresses' map points at the speed below; no map service."
    ),
)

TRAVEL_MINUTES: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="travel_minutes",
    value_type=SettingValueType("integer"),
    default=30,
    min_value=1,
    max_value=600,
    label="Travel minutes where the time is fixed",
)

TRAVEL_SPEED: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="travel_speed_kmh",
    value_type=SettingValueType("integer"),
    default=25,
    min_value=1,
    max_value=200,
    label="Travel speed in km/h, along the straight line",
)

REVIEW_BEFORE_APPROVAL: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="review_before_approval",
    value_type=SettingValueType("boolean"),
    default=False,
    label="A visit is approved only when every review point is met",
    description="Or does not apply. Off: the review is written where wanted.",
)

OTHERS_APPROVE_MATERIAL: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="others_approve_material",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Somebody else approves a visit's material",
    description=(
        "Off: whoever did the visit may approve it, which takes what they used "
        "out of stock."
    ),
)

CONTRACTORS_SEE: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="contractors_see_visits",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Contractors see their visits",
    description="Off: the contractor portal shows no visit.",
)

RIGHT_FIRST_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="right_first_time_days",
    value_type=SettingValueType("integer"),
    default=14,
    label="Days after a visit within which another visit means it wasn't right",
)

OFFER_HOURS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="offered_hours",
    value_type=SettingValueType("string"),
    default="9,11,13,15",
    label="Start hours offered to customers",
    description="Hours of the day, comma between them.",
)

SERVICE_STARTS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="service_ready_when",
    value_type=SettingValueType("string"),
    default="done",
    label="An installed service is ready when the visit is",
    description="done: finished by the installer. checked: approved by staff.",
    allowed={"done", "checked"},
)

DISPUTES_TOLD: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="disputed_visit_roles",
    value_type=SettingValueType("string"),
    default="admin",
    label="Who is told when a customer does not agree",
    description="Role names, comma between them.",
)

HELD_TOLD: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="held_visit_roles",
    value_type=SettingValueType("string"),
    default="admin",
    label="Who is told when a sold visit waits for payment again",
    description="Role names, comma between them.",
)

KEPT_PRESS_TRIES: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders"),
    key="kept_press_tries",
    value_type=SettingValueType("integer"),
    default=8,
    min_value=1,
    max_value=30,
    label="Tries at a press that waited for the finance application",
    description=(
        "A press made while the finance application had the visit is finished "
        "when it releases it. A try that fails is made again, later each time."
    ),
)

register_specs(
    [
        CUSTOMERS_CHOOSE,
        CUSTOMERS_MOVE,
        MOVE_NOTICE_HOURS,
        CUSTOMERS_SEE_PROGRESS,
        INSTALLERS_SHOW_PHOTOS,
        TECHNICIAN_DAY,
        KEPT_PRESS_TRIES,
        INSTALLERS_SEE,
        OFFER_DAYS,
        PHONE_DAYS,
        REVIEW_BEFORE_APPROVAL,
        OTHERS_APPROVE_MATERIAL,
        TRAVEL,
        TRAVEL_MINUTES,
        TRAVEL_SPEED,
        CONTRACTORS_SEE,
        OFFER_HOURS,
        SERVICE_STARTS,
        RIGHT_FIRST_DAYS,
        DISPUTES_TOLD,
        HELD_TOLD,
        SOLD_ITEMS_NEEDING_A_VISIT,
        CLOSE_OPEN_VISITS,
        *STARTING.values(),
    ]
)

__all__ = ["CLOSE_OPEN_VISITS", "STARTING", "SOLD_ITEMS_NEEDING_A_VISIT"]
