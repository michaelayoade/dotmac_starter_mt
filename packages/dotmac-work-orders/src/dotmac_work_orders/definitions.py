"""What a visit is: fields, statuses, actions, and what an installer sees."""

from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import UUID

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    choice,
    currency,
    existing,
    flag,
    helped,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    must,
    named_by,
    none,
    quantity,
    reference,
    restricted,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.record_forms import chosen_questionnaire
from dotmac_kernel.suggestions import Suggested, suggested
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_party import module as _party  # noqa: F401  (declares "party")
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped

from dotmac_work_orders.billing import paid_companies
from dotmac_work_orders.booking import open_times
from dotmac_work_orders.field import people_for, taken_lines
from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import SCHEMA, VisitMaterial, WorkOrder
from dotmac_work_orders.phone import SHOWN_STATUSES

VISIT_CHANGE = "work_orders.visit.change"
MATERIAL_BOOK = "work_orders.material.book"
EARNING_APPROVE = "work_orders.earning.approve"
#: See and write what an installer earns, on whatever visit one may read.
EARNING_READ = "work_orders.earning.read"
REVIEW = "work_orders.visit_review.change"
DONE_EVENT = "work_orders.visit.done.v1"
#: The finished work was not good and the visit is open again.
SENT_BACK_EVENT = "work_orders.visit.sent_back.v1"
INSTALLER = "installer"


class AskedBy(StrEnum):
    US = "us"
    CUSTOMER = "customer"


class VisitSort(StrEnum):
    INSTALLATION = "installation"
    REPAIR = "repair"
    SURVEY = "survey"
    OTHER = "other"


class Signoff(StrEnum):
    SIGNED = "signed"
    REFUSED = "refused"


class SignoffBy(StrEnum):
    CUSTOMER_PORTAL = "customer_portal"
    TYPED_IN = "typed_in"


class PointResult(StrEnum):
    NOT_REVIEWED = "not_reviewed"
    MET = "met"
    NOT_MET = "not_met"
    NOT_APPLICABLE = "not_applicable"


class OldDevice(StrEnum):
    TAKEN_ALONG = "taken_along"
    LEFT = "left"
    LOST = "lost"
    KEPT = "kept_by_customer"


_SEEN = Use.LIST | Use.PAGE | Use.FILE | Use.API
_GIVEN = _SEEN | Use.FORM | Use.LOAD
_MADE = _SEEN | Use.CREATE | Use.LOAD

_RUNNING = ("draft", "offered", "scheduled", "dispatched", "in_progress", "paused")
_PLANNED = ("scheduled", "dispatched", "in_progress", "paused")


def _step(
    code: str,
    label: str,
    from_states: tuple[str, ...],
    to: str = "",
    right: str = VISIT_CHANGE,
    reason: bool = False,
    sets: tuple[str, ...] = (),
    asks: tuple[str, ...] = (),
    decides: bool = False,
    optional: tuple[str, ...] = (),
    **more: Any,
) -> Any:
    return action(
        code,
        label,
        right=right,
        from_states=from_states,
        to=to,
        reason=reason,
        sets=sets,
        asks=asks,
        decides=decides,
        optional=optional,
        **more,
    )


_WHEN = ("scheduled_start", "scheduled_end")


#: The stock command a visit's material goes out by.
_STOCK = ("inventory.stock_movement.book",)

_STEPS = steps(
    "status",
    start=Status.DRAFT.value,
    running=_RUNNING,
    actions=(
        action(
            "plan",
            "Plan",
            right=VISIT_CHANGE,
            from_states=("draft", "offered"),
            to="scheduled",
            sets=_WHEN,
            ask={
                "installer": suggested("Installer", of=people_for),
                "asked_by": choice("Asked for by", AskedBy),
            },
            optional=("installer", "scheduled_end", "asked_by"),
            undone_by="put_on_hold",
        ),
        # the customer is asked to choose; a sold line does it by itself
        action(
            "offer",
            "Offer times to the customer",
            right=VISIT_CHANGE,
            from_states=("draft",),
            to="offered",
            follows=("line_sold", "order_paid"),
            undone_by="put_on_hold",
        ),
        # a sold line's visit nobody has set out for, while the order waits
        lets_go(
            action(
                "put_on_hold",
                "Hold for payment",
                right=VISIT_CHANGE,
                from_states=("offered", "scheduled"),
                to="draft",
                follows=("order_held",),
                undone_by="plan",
            )
        ),
        # the customer's own act, in their portal
        action(
            "choose_time",
            "Choose a time",
            right=VISIT_CHANGE,
            from_states=("offered",),
            to="scheduled",
            ask={"time": suggested("Time", of=open_times)},
            undone_by="put_on_hold",
        ),
        action(
            "move_time",
            "Move to another time",
            right=VISIT_CHANGE,
            from_states=("scheduled",),
            to="scheduled",
            ask={"time": suggested("Time", of=open_times)},
            undone_by="can't be undone, because it is moved again the same way",
        ),
        action(
            "move",
            "Move",
            right=VISIT_CHANGE,
            from_states=("scheduled", "dispatched", "paused"),
            reason=True,
            sets=_WHEN,
            ask={
                "installer": suggested("Installer", of=people_for),
                "asked_by": choice("Asked for by", AskedBy),
            },
            optional=("installer", "scheduled_end", "asked_by"),
            undone_by="can't be undone, because it is moved again the same way",
        ),
        _step(
            "accept",
            "Accept",
            ("scheduled", "dispatched"),
            "dispatched",
            undone_by="can't be undone, because it records that the offer was accepted",
        ),
        # nobody presses it: the installer's visits are handed back
        _step(
            "back_to_planner",
            "Back to the planner",
            ("dispatched",),
            "scheduled",
            follows=("installer_gone",),
            job_only=True,
            undone_by="accept",
        ),
        _step(
            "en_route",
            "On the way",
            ("scheduled", "dispatched"),
            "dispatched",
            undone_by="can't be undone, because it records that somebody set out",
        ),
        _step(
            "arrived",
            "Arrived",
            ("scheduled", "dispatched", "paused"),
            undone_by="can't be undone, because it records that somebody arrived",
        ),
        _step(
            "do_earlier",
            "Earlier in the day",
            ("scheduled", "dispatched", "paused"),
            undone_by="can't be undone, because the visit is moved again the same way",
        ),
        _step(
            "left",
            "Left",
            ("in_progress", "paused", "completed"),
            undone_by="can't be undone, because it records that somebody left",
        ),
        _step(
            "assign",
            "Choose by rules",
            ("draft", "offered", "scheduled"),
            undone_by="can't be undone, because somebody else is assigned the same way",
        ),
        _step(
            "start",
            "Start",
            ("scheduled", "dispatched", "paused"),
            "in_progress",
            undone_by="pause",
        ),
        _step(
            "pause",
            "Pause",
            ("in_progress",),
            "paused",
            undone_by="start",
        ),
        action(
            "use_material",
            "Record material",
            right=VISIT_CHANGE,
            from_states=("in_progress", "paused"),
            ask={
                "item_code": text("Item code", 80),
                "quantity": quantity("Quantity"),
                "serial_numbers": text("Serial numbers"),
            },
            optional=("serial_numbers",),
            undone_by="take_back",
        ),
        action(
            "take_back",
            "Take material back",
            right=VISIT_CHANGE,
            from_states=("in_progress", "paused"),
            ask={
                # seen by the installer too: the lines are on their own visit
                "material": Suggested("Material", taken_lines, seen_only=True),
                "how_many": quantity("How many; empty for all"),
            },
            optional=("how_many",),
            undone_by="use_material",
        ),
        action(
            "sign_off",
            "Customer signs off",
            right=VISIT_CHANGE,
            from_states=("in_progress", "paused", "completed"),
            ask={
                "signer": text("Name of who signs", 120),
                "agrees": flag("They confirm the work is done", False),
            },
            undone_by=(
                "can't be undone, because what the customer signed stays as signed"
            ),
        ),
        lets_go(
            action(
                "refused_to_sign",
                "Customer refused to sign",
                right=VISIT_CHANGE,
                from_states=("in_progress", "paused", "completed"),
                reason=True,
                undone_by=(
                    "can't be undone, because it records that the customer refused"
                ),
            )
        ),
        # the customer's own answer, in their portal
        action(
            "agree",
            "I agree",
            right=VISIT_CHANGE,
            from_states=("completed", "approved"),
            undone_by="can't be undone, because it records what the customer said",
        ),
        lets_go(
            action(
                "disagree",
                "I don't agree, because",
                right=VISIT_CHANGE,
                from_states=("completed", "approved"),
                reason=True,
                undone_by="can't be undone, because it records what the customer said",
            )
        ),
        _step(
            "complete",
            "Done",
            ("in_progress",),
            "completed",
            sets=("old_device",),
            # asked by the owner only where the service is moving
            optional=("old_device",),
            undone_by="send_back",
        ),
        # the work isn't good: whoever may approve it opens the visit again;
        # an approved one first has its approval taken back
        lets_go(
            _step(
                "send_back",
                "Not good, send back",
                ("completed",),
                "paused",
                right=MATERIAL_BOOK,
                reason=True,
                undone_by="complete",
            )
        ),
        lets_go(
            _step(
                "send_back_to_planner",
                "Not good, back to the planner",
                ("completed",),
                "draft",
                right=MATERIAL_BOOK,
                reason=True,
                undone_by="plan",
            )
        ),
        lets_go(
            _step(
                "not_done",
                "Not done",
                _PLANNED,
                "canceled",
                reason=True,
                undone_by="can't be undone, because a new visit is made instead",
            )
        ),
        action(
            "write_customer",
            "Write to the customer",
            right=VISIT_CHANGE,
            from_states=_PLANNED,
            ask={"message": text("Message", 2000)},
            undone_by=(
                "can't be undone, because a message that was sent cannot be called back"
            ),
        ),
        # a draft nobody has planned; a cancelled sold line takes it too
        lets_go(
            action(
                "cancel",
                "Cancel",
                right=VISIT_CHANGE,
                from_states=("draft", "offered"),
                to="canceled",
                reason=True,
                follows=("line_cancelled", "device_back"),
                undone_by="can't be undone, because a new visit is made instead",
            )
        ),
        # the finished job looked at point by point, the company's own points
        action(
            "review",
            "Review by points",
            right=REVIEW,
            from_states=("completed",),
        ),
        action(
            "follow_up",
            "Make a follow-up visit",
            right=VISIT_CHANGE,
            from_states=("completed", "approved", "canceled"),
            # the reason is staff's and stays in the history; only this is
            # written on the new visit, which contractors read
            reason=True,
            ask={"left_to_do": text("What is left to do (the contractor reads this)")},
        ),
        _step(
            "approve",
            "Approve visit",
            ("completed",),
            "approved",
            right=MATERIAL_BOOK,
            asks=_STOCK,
            decides=True,
            undone_by="take_back_approval",
        ),
        # material booked wrongly: the stock movement is reversed, the visit
        # is done again and its lines can be put right
        lets_go(
            _step(
                "take_back_approval",
                "Take the approval back",
                ("approved",),
                "completed",
                right=MATERIAL_BOOK,
                reason=True,
                asks=("inventory.stock_movement.reverse",),
                undone_by="approve",
                warns="Take the approval back? The booked material comes back "
                "into the store under this right. An amount already on a booked "
                "bill stays approved.",
            )
        ),
        action(
            "approve_earning",
            "Approve amount",
            right=EARNING_APPROVE,
            from_states=("completed", "approved"),
            # only where the installer works for more than one company
            ask={"paid_company": suggested("Company paid", of=paid_companies)},
            optional=("paid_company",),
            undone_by="take_back_earning",
        ),
        lets_go(
            action(
                "take_back_earning",
                "Take back the amount",
                right=EARNING_APPROVE,
                from_states=("completed", "approved"),
                reason=True,
                undone_by="approve_earning",
            )
        ),
        # ends an asking back that another application has not answered
        action(
            "leave_it_approved",
            "Leave it approved",
            right=EARNING_APPROVE,
            from_states=("completed", "approved"),
        ),
        # what a person pressed while another application had the visit, done
        # by the job once it is released; offered to nobody (`jobs.kept_presses`)
        lets_go(
            action(
                "finish_send_back",
                "Sent back, as asked",
                right=MATERIAL_BOOK,
                from_states=("completed",),
                to="paused",
                reason=True,
                undone_by="complete",
                job_only=True,
            )
        ),
        lets_go(
            action(
                "finish_send_back_to_planner",
                "Back to the planner, as asked",
                right=MATERIAL_BOOK,
                from_states=("completed",),
                to="draft",
                reason=True,
                undone_by="plan",
                job_only=True,
            )
        ),
        lets_go(
            action(
                "finish_take_back_earning",
                "Amount taken back, as asked",
                right=EARNING_APPROVE,
                from_states=("completed", "approved"),
                reason=True,
                job_only=True,
            )
        ),
    ),
    open={
        **{
            name: _PLANNED
            for name in (
                "description",
                "address",
                "access_notes",
                "contact_name",
                "contact_phone",
                "installer_id",
                "warehouse_id",
                "project_id",
                "task_id",
                "skills",
                "estimated_duration_minutes",
            )
        },
        "questionnaire": ("scheduled", "dispatched", "paused"),
        "minimum_photo_count": ("scheduled", "dispatched", "paused"),
        "earning_amount": (*_PLANNED, "completed"),
        "earning_currency": (*_PLANNED, "completed"),
        # what was used is recorded until staff approve the visit
        "lines:visit_material": ("in_progress", "paused", "completed"),
        "lines:visit_review": ("completed",),
    },
)

existing(
    WorkOrder,
    kind(
        "visit",
        "Visit",
        read="work_orders.visit.read",
        change=VISIT_CHANGE,
        lifecycle=_STEPS,
        must=(
            must("customer_id", at="offer"),
            must("installer_id", at="approve_earning"),
            must("earning_amount", at="approve_earning"),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        # what others see of a visit includes its title: the number, not what
        # staff typed
        title="public_id",
        files=(
            "draft",
            "offered",
            "scheduled",
            "dispatched",
            "in_progress",
            "paused",
            "completed",
        ),
        shown=(
            shown_to(
                INSTALLER,
                # no list file: one press would give every customer's details
                only={"status": SHOWN_STATUSES},
                attaches=("in_progress", "paused"),
                fields=(
                    "public_id",
                    "title",
                    "description",
                    "status",
                    "scheduled_start",
                    "scheduled_end",
                    "day_order",
                    "press_arrived",
                    "press_left",
                    "address",
                    "access_notes",
                    "contact_name",
                    "contact_phone",
                    "outcome_reason",
                    "held_why",
                    "old_device",
                    "new_address",
                    "plan_on_the_day",
                    "material_used",
                    "time_worked",
                    "signoff",
                    "signed_name",
                    "signed_at",
                    "signoff_reason",
                    "signoff_by",
                ),
                account="installer_id",
                actions=(
                    "use_material",
                    "take_back",
                    "sign_off",
                    "refused_to_sign",
                    "accept",
                    "en_route",
                    "arrived",
                    "left",
                    "do_earlier",
                    "start",
                    "pause",
                    "complete",
                    "not_done",
                ),
            ),
            shown_to(
                CUSTOMER,
                # only what was marked for them
                files=True,
                fields=(
                    "public_id",
                    "work_type",
                    "status",
                    "address",
                    "scheduled_start",
                    "scheduled_end",
                    "completed_at",
                    "signoff",
                    "signoff_by",
                    "signed_name",
                    "signed_at",
                    "signoff_reason",
                    "who_comes",
                    "progress",
                ),
                # theirs when the visit names their party, whether or not the
                # service is still there
                through=named_by(
                    "customers.customer",
                    account="id",
                    record="party_id",
                    column="customer_id",
                    while_={"status": ("new", "active", "suspended", "blocked")},
                ),
                # no draft: until times are offered or agreed the service's page
                # says the visit is being planned
                only={
                    "status": (
                        "offered",
                        "scheduled",
                        "dispatched",
                        "in_progress",
                        "paused",
                        "completed",
                        "approved",
                    )
                },
                own_only="whether somebody who helps sees it is not decided",
                actions=("agree", "disagree", "choose_time", "move_time"),
                starts_on=("agree", "disagree"),
                follows={
                    "choose_time": "Customers choose the time of an installation",
                    "move_time": "Customers move the day of a planned visit",
                },
                area="service",
                waits={"status": ("offered",)},
            ),
        ),
        same_record=("public_id",),
        ends=kept("A visit is cancelled or completed; it stays."),
    ),
    forms=True,
    public_id=text("Number", 80, uses=_MADE | Use.SEARCH),
    follows_id=link("visit", "Follows visit", uses=_SEEN | Use.FILTER),
    title=text("Title", 200, uses=_GIVEN | Use.SEARCH),
    description=helped(
        text("Description", uses=_GIVEN),
        "Contractors read this. Keep phone numbers and door codes out of it.",
    ),
    priority=text("Priority", 20, uses=_GIVEN | Use.FILTER),
    status=choice("Status", Status, uses=_SEEN | Use.FILTER),
    work_type=choice("Sort", VisitSort, uses=_GIVEN | Use.FILTER),
    customer_id=link_outside(
        "kernel",
        "party",
        "Customer",
        prerequisite="party_person_catalog.v1",
        uses=_GIVEN | Use.FILTER,
    ),
    scheduled_start=moment("Planned from", uses=_SEEN | Use.FILTER | Use.SORT),
    scheduled_end=moment("Planned to", uses=_SEEN | Use.FILTER),
    # the list of sold visits with no customer reads them
    order_line_id=reference(
        "Order line", why="the sold line it was drafted from", uses=Use.FILTER
    ),
    sold_line_id=reference(
        "Sold line", why="the sold line of the project that asked", uses=Use.FILTER
    ),
    first_agreed_start=moment("First agreed", uses=_SEEN),
    estimated_duration_minutes=whole("Minutes expected", minimum=0, uses=_GIVEN),
    skills=text("Skills asked for", 255, uses=_GIVEN),
    project_id=reference(
        "Project",
        why="a project, where projects are installed",
        of="projects.project",
        kept="project_name",
        uses=_GIVEN,
    ),
    project_name=text("Project name", 200, uses=Use.LIST),
    task_id=reference(
        "Task",
        why="a task, where projects are installed",
        of="projects.task",
        kept="task_title",
    ),
    task_title=text("Task name", 200, uses=Use.LIST),
    ticket_id=reference(
        "Ticket",
        why="a ticket, where ticketing is installed",
        of="ticketing.ticket",
        of_variant=True,
        kept="ticket_title",
        uses=_GIVEN | Use.FILTER,
    ),
    ticket_title=text("Ticket name", 200, uses=Use.LIST),
    service_id=reference(
        "Service",
        why="a service, where services are installed",
        of="services.service",
        kept="service_title",
        uses=_GIVEN | Use.FILTER,
    ),
    service_title=text("Service name", 200, uses=Use.LIST),
    change_request_id=reference(
        "Change request",
        why="a move or change, where service changes are installed",
        of="service_changes.change_request",
        uses=_GIVEN | Use.FILTER,
    ),
    order_cancelled_at=moment("Sales order cancelled", uses=_SEEN | Use.FILTER),
    accepted_at=moment("Accepted", uses=_SEEN),
    en_route_at=moment("On the way", uses=_SEEN),
    arrived_at=moment("Arrived", uses=_SEEN),
    left_at=moment("Left", uses=_SEEN),
    canceled_at=moment("Called off", uses=_SEEN),
    day_order=text("Order in the day", 16, uses=_SEEN | Use.SORT),
    total_active_seconds=whole("Seconds worked", uses=Use.FILE | Use.API),
    installer_id=link_outside(
        "kernel",
        "party",
        "Installer",
        prerequisite="party_person_catalog.v1",
        uses=_GIVEN | Use.FILTER | Use.SORT,
    ),
    address=text("Address", 255, uses=_GIVEN | Use.SEARCH),
    access_notes=text("Access notes", uses=_GIVEN),
    contact_name=text("Contact", 200, uses=_GIVEN),
    contact_phone=text("Contact phone", 40, uses=_GIVEN),
    questionnaire=text("Questionnaire", 80, uses=_GIVEN),
    service_ref=text("Service reference", 80, uses=_SEEN),
    warehouse_id=text("Material from", 36, uses=_GIVEN),
    minimum_photo_count=whole("Photos needed", uses=_GIVEN),
    outcome_reason=text("Why not done", uses=_SEEN),
    held_why=text("Held", 120, uses=_SEEN),
    signoff=choice("Sign-off", Signoff, uses=_SEEN | Use.FILTER),
    signed_name=text("Signed by", 120, uses=_SEEN),
    signed_at=moment("Signed or refused", uses=_SEEN),
    signoff_reason=text("Why not signed", 255, uses=_SEEN),
    signoff_by=choice("Given by", SignoffBy, uses=_SEEN),
    moving=flag("Moves a service", False, uses=_SEEN),
    old_device=choice("Old device", OldDevice, uses=_SEEN),
    started_at=moment("Started", uses=_SEEN),
    completed_at=moment("Done on", uses=_SEEN),
    material_booked_at=moment("Material booked", uses=_SEEN),
    # what an installer earns is that person's: the four ask their own right,
    # and the installer reads their own as "You earn"
    earning_currency=restricted(currency("Currency", uses=_GIVEN), EARNING_READ),
    earning_amount=restricted(
        amount("Installer earns", currency="earning_currency", uses=_GIVEN),
        EARNING_READ,
    ),
    earning_approved_at=moment("Amount approved", uses=_SEEN),
    earning_payee_id=restricted(
        link_outside(
            "kernel",
            "party",
            "Company paid",
            prerequisite="party_person_catalog.v1",
            uses=_SEEN,
        ),
        EARNING_READ,
    ),
    earning_own_staff=restricted(
        flag("Our own employee", False, uses=_SEEN), EARNING_READ
    ),
)
chosen_questionnaire(WorkOrder, "questionnaire")

existing(
    VisitMaterial,
    kind(
        "visit_material",
        "Material",
        read="work_orders.visit_material.read",
        change="work_orders.visit_material.change",
        lifecycle=none("belongs to its visit"),
        sees=THROUGH_PARENT,
        parent="work_order_id",
        numbered=True,
        title="line",
        ends=kept("What was used on a visit."),
    ),
    forms=True,
    work_order_id=link("visit", "Visit", uses=_MADE),
    line=whole("Line", uses=Use.LIST),
    item_id=text("Item", 36, uses=_GIVEN),
    quantity=quantity("Quantity", uses=_GIVEN),
    lot_code=text("Lot", 100, uses=_GIVEN),
    serial_numbers=text("Serial numbers", uses=_GIVEN),
)


class ReviewPoint(Record):
    """One thing the company looks for in a finished job."""

    __tablename__ = "review_points"
    __kind__ = kind(
        "review_point",
        "Review point",
        read="work_orders.review_point.read",
        change="work_orders.review_point.change",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_review_points_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Point", 200, uses=_GIVEN | Use.SEARCH)
    active: Mapped[bool] = flag("Active", True, uses=_SEEN, switches=True)


class VisitReview(Record):
    """What was said of one point on one finished visit. A point's result is
    of the job, not a mark of a person, and nothing adds them up."""

    __tablename__ = "visit_reviews"
    __kind__ = kind(
        "visit_review",
        "Review of a visit",
        plural="Reviews of visits",
        read="work_orders.visit_review.read",
        change=REVIEW,
        lifecycle=none("belongs to its visit"),
        sees=THROUGH_PARENT,
        parent="work_order_id",
        numbered=True,
        title="line",
        ends=kept("What was found when the job was looked at."),
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "work_order_id", "line", name="uq_visit_reviews_line"
        ),
        UniqueConstraint(
            "tenant_id", "work_order_id", "point_id", name="uq_visit_reviews_point"
        ),
        {"schema": SCHEMA},
    )

    work_order_id: Mapped[UUID] = link("visit", "Visit", uses=_MADE)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    point_id: Mapped[UUID] = link("review_point", "Point", uses=_MADE)
    result: Mapped[str] = choice(
        "Result", PointResult, default=PointResult.NOT_REVIEWED, uses=_GIVEN
    )
    note: Mapped[str | None] = text("Note", 500, uses=_GIVEN)
