"""Installable manifest for the tenant-only inventory owner."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import other_work
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec, TaskSpec
from dotmac_kernel.lists import ActionField, ActionRefused, FilterSpec, ListContext
from dotmac_kernel.modules import LinkRef, MoneyTable
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.taken_back import switched_off
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from sqlalchemy import String, cast, literal, select

from dotmac_inventory import (
    customer_devices,
    held_accounts,
    ledger_choice,
    other_stock,
    receipt_booking,
    reports,
    stock_share,
    store_request,
    store_request_answer_share,
    store_request_share,
    store_request_waiting,
)
from dotmac_inventory import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_inventory.accounts import NAMES_POINT
from dotmac_inventory.contracts import SerialStatus
from dotmac_inventory.drafts import changing, creating, naming_other_work
from dotmac_inventory.events import CancelledArgs, SoldLineArgs
from dotmac_inventory.models import (
    STORE_APPROVE,
    STORE_ASK,
    STORE_FOLLOW,
    STORE_READ_ALL,
    TENANT_TABLES,
    Item,
    ItemCategory,
    Lot,
    MaterialRequest,
    MaterialRequestLine,
    MovementSerial,
    OtherStock,
    ReturnCondition,
    Serial,
    StockBalance,
    StockDemand,
    StockDocument,
    StockDocumentLine,
    StockLevel,
    StockMovement,
    StockPostingAccounts,
    StockReservation,
    StoreRequest,
    StoreRequestLine,
    Unit,
    Warehouse,
    WarehousePlace,
)
from dotmac_inventory.month import MONTH_ITEMS, MONTH_MOVEMENTS
from dotmac_inventory.settings import AREA, SPECS, STORE_SPECS

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "count_approval_above": (("inventory.stock_movement.book",),),
    "count_needs_approval": (("inventory.stock_movement.book",),),
    "count_second_person": (("inventory.stock_movement.book",),),
    "store_request_approve_buy": (("inventory.store_request.ask",),),
    "store_request_approve_material": (("inventory.store_request.ask",),),
    "store_request_usual_store": (),
    "store_request_not_taken_days": (),
    "sale_hold_days": (),
    "take_back_pieces": (),
    "issue_requests_after_hours": (),
}

_COMMANDS = (
    "inventory.reservation.reserve",
    "inventory.reservation.cancel",
    "inventory.reservation.expire",
    *names_of("inventory", StockDocument),
    "inventory.stock_movement.difference",
    "inventory.serial_number.checked",
    "inventory.serial_number.broken",
    "inventory.serial_number.thrown_away",
    "inventory.serial_number.lost",
    "inventory.serial_number.sent_back",
    *names_of("inventory", MaterialRequest),
    *names_of("inventory", StoreRequest),
)

#: The daily look for low stock; ``notices`` swaps its handler to tell people.
LEVELS_JOB: Final = "inventory.stock_levels"


def _text(key: str, words: str) -> LocalizedText:
    return LocalizedText(f"inventory.{key}", words)


_ITEM_ONLY = _text("item_row_only", "Only an item is marked, not a place or a serial")


def _field_mark(usable: bool) -> Any:
    def mark(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        if not other_stock.set_usable(ctx.db, ctx.tenant_id, record_id, usable):
            raise ActionRefused(_ITEM_ONLY)

    return mark


# The answers are read where the module's commands are, which import this file.
def _issued(*asked: Any) -> Any:
    from dotmac_inventory.requests import issued_column

    return issued_column(*asked)


def _waiting(*asked: Any) -> Any:
    from dotmac_inventory.requests import waiting_column

    return waiting_column(*asked)


def _later(where: str, name: str) -> Any:
    def answer(*asked: Any) -> Any:
        from importlib import import_module

        return getattr(import_module(f"dotmac_inventory.{where}"), name)(*asked)

    # read by the check of presses (scripts/press_answers.py)
    answer.__dict__["__runs__"] = f"dotmac_inventory.{where}:{name}"
    return answer


def _sold(name: str) -> Any:
    def answer(*asked: Any) -> Any:
        from dotmac_inventory import sold

        return getattr(sold, name)(*asked)

    answer.__dict__["__runs__"] = f"dotmac_inventory.sold:{name}"
    return answer


class _StockCost:
    """What a project cost in stock, said to the projects module."""

    label = "Material from stock"
    right = "inventory.stock_movement.read"

    def totals(self, ctx: Any, project_id: Any) -> Any:
        from dotmac_inventory.requests import cost_totals

        return cost_totals(ctx, project_id)


class _LineWork:
    """What the sales order asks; answered where the reservations are read."""

    def state(self, db: Any, tenant_id: Any, line_id: Any) -> str:
        from dotmac_inventory.sold import LineWork

        return LineWork().state(db, tenant_id, line_id)

    def started(self, db: Any, tenant_id: Any, line_id: Any) -> bool:
        from dotmac_inventory.sold import LineWork

        return LineWork().started(db, tenant_id, line_id)

    def delivery(self, *asked: Any) -> str:
        from dotmac_inventory.sold import LineWork

        return LineWork().delivery(*asked)

    def bills_itself(self, *asked: Any) -> bool:
        return False


def _return(ctx: Any, record_id: Any, values: Any) -> None:
    from dotmac_inventory.requests import return_to_store

    return_to_store(ctx, record_id, values)


def _returned(*asked: Any) -> Any:
    from dotmac_inventory.requests import returned_column

    return returned_column(*asked)


def _give_back(ctx: Any, record_id: Any, values: Any) -> None:
    from dotmac_inventory.requests import give_back

    give_back(ctx, record_id, values)


def _in_transit(name: str) -> Any:
    def act(ctx: Any, record_id: Any, values: Any) -> None:
        from dotmac_inventory import transit

        getattr(transit, name)(ctx, record_id, values)

    return act


def _not_coming_back(scope: Any, value: str) -> Any:
    """The pieces that were out and are written down as not coming back."""
    return select(Serial.id).where(
        Serial.tenant_id == scope.tenant_id,
        Serial.status == SerialStatus.LOST.value,
    )


def _cost_it_went_at(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, Decimal]:
    """What each piece that is out, or lost, cost when it last went out."""
    rows = db.execute(
        select(MovementSerial.serial_id, StockMovement.unit_cost)
        .join(StockMovement, StockMovement.id == MovementSerial.movement_id)
        .join(Serial, Serial.id == MovementSerial.serial_id)
        .where(
            StockMovement.tenant_id == scope.tenant_id,
            MovementSerial.serial_id.in_(ids),
            Serial.status.in_((SerialStatus.ISSUED.value, SerialStatus.LOST.value)),
            StockMovement.quantity_delta < 0,
            StockMovement.reversal_of.is_(None),
        )
        .order_by(StockMovement.created_at)
    )
    return {row.serial_id: row.unit_cost for row in rows}  # the last one stands


def _moved_with(scope: Any, value: str) -> Any:
    """The movements a piece went through: where it was."""
    return (
        select(StockDocument.id)
        .join(
            StockMovement,
            StockMovement.source_ref.like(
                literal("stock_movement:") + cast(StockDocument.id, String) + ":%"
            ),
        )
        .join(MovementSerial, MovementSerial.movement_id == StockMovement.id)
        .where(
            StockDocument.tenant_id == scope.tenant_id,
            MovementSerial.serial_id == UUID(value),
        )
    )


_ITEM_CATEGORY = resource(
    ItemCategory,
    taken_back=switched_off("Change or switch off a category on its own page."),
    actions=(ledger_choice.CHOOSE_ACCOUNTS, ledger_choice.MOVE_GROUP),
    check=ledger_choice.guarded(
        ItemCategory, ("stock_account", "cost_account", "adjustment_account")
    ),
    refusals=ledger_choice.REFUSALS,
    asks_rights=lambda: (ledger_choice.RIGHT,),
)

#: The store asked is chosen from their stock list, never typed.
_STORE_ASKED: Final = ActionField(
    "store",
    _text("store_asked", "Store"),
    kind="select",
    options=store_request.store_choices,
    help=_text("store_usual", "Empty: the usual store; to buy, none."),
)

_RESOURCES = (
    _ITEM_CATEGORY,
    resource(Unit),
    resource(ReturnCondition),
    resource(
        Item,
        actions=(ledger_choice.MOVE_ITEM,),
        computed=(
            computed(
                "ledger_accounts",
                "Ledger accounts that apply",
                _later("accounts", "applied_column"),
                permission="inventory.stock_posting.read",
                uses=Use.PAGE,
            ),
        ),
        check=ledger_choice.guarded(Item, ("stock_account", "cost_account")),
        refusals=ledger_choice.ITEM_REFUSALS,
        asks_rights=lambda: ("inventory.stock_posting.read", ledger_choice.RIGHT),
    ),
    resource(
        Warehouse,
        actions=(
            action(
                "make_default",
                _text("make_default", "Make default"),
                "inventory.warehouse.change",
                _later("controls", "make_default"),
                confirm=_text("make_default_confirm", "Make this the default?"),
            ),
            action(
                "use_for_transit",
                _text("use_for_transit", "Hold goods on the way here"),
                "inventory.warehouse.change",
                _later("controls", "use_for_transit"),
                confirm=_text("use_for_transit_confirm", "Use for goods on the way?"),
            ),
            action(
                "stop_transit",
                _text("stop_transit", "Stop holding goods on the way"),
                "inventory.warehouse.change",
                _later("controls", "stop_transit"),
                confirm=_text("stop_transit_confirm", "Stop using it for that?"),
            ),
            action(
                "count_sheet",
                _text("count_sheet", "Start a count"),
                "inventory.stock_movement.change",
                _later("counting", "count_sheet"),
                confirm=_text("count_sheet_confirm", "Prepare a count sheet?"),
            ),
        ),
    ),
    resource(WarehousePlace),
    resource(
        Serial,
        computed=(
            computed(
                "cost_when_it_went",
                "Cost when it went out",
                _cost_it_went_at,
                type=ColumnType.DECIMAL,
                permission="inventory.cost.read",
            ),
        ),
        saved_filters=(among("not_coming_back", _not_coming_back),),
        filter_words=(
            FilterSpec(
                "not_coming_back",
                _text("filter_not_coming_back", "Not coming back"),
                options=(("yes", _text("not_coming_back_yes", "Yes")),),
            ),
        ),
        actions=(
            action(
                "take_back",
                _text("take_back", "Came back"),
                "inventory.stock_movement.book",
                _later("returns_in", "take_back"),
                ask=(
                    ActionField(
                        "found",
                        _text("condition", "Condition"),
                        "record",
                        required=True,
                        record="return_condition",
                    ),
                    ActionField(
                        "into",
                        _text("warehouse", "Warehouse"),
                        "record",
                        required=True,
                        record="warehouse",
                    ),
                ),
            ),
            action(
                "repaired",
                _text("repaired", "Repaired"),
                "inventory.stock_movement.book",
                _later("returns_in", "repaired"),
                ask=(
                    ActionField(
                        "found",
                        _text("condition", "Condition"),
                        "record",
                        required=True,
                        record="return_condition",
                    ),
                    ActionField(
                        "into",
                        _text("warehouse", "Warehouse"),
                        "record",
                        required=True,
                        record="warehouse",
                    ),
                ),
            ),
            action(
                "thrown_away",
                _text("thrown_away", "Thrown away"),
                "inventory.stock_movement.book",
                _later("returns_in", "thrown_away"),
                confirm=_text("thrown_away_confirm", "Record it as thrown away?"),
            ),
            action(
                "sent_back",
                _text("sent_back", "Sent back to the supplier"),
                "inventory.stock_movement.book",
                _later("returns_in", "sent_back"),
                ask=(
                    ActionField(
                        "why",
                        _text("sent_back_why", "Reason"),
                        "textarea",
                        required=True,
                        max_length=240,
                    ),
                ),
                confirm=_text(
                    "sent_back_confirm",
                    "Record it as sent back? Receive a replacement at cost 0.",
                ),
            ),
            action(
                "checked",
                _text("checked", "Checked"),
                "inventory.stock_movement.book",
                _later("returns_in", "checked"),
                ask=(
                    ActionField(
                        "found",
                        _text("condition", "Condition"),
                        "record",
                        required=True,
                        record="return_condition",
                    ),
                ),
            ),
        ),
    ),
    resource(
        Lot,
        actions=(
            action(
                "quarantine",
                _text("quarantine", "Quarantine"),
                "inventory.lot.quarantine",
                _later("controls", "quarantine"),
                ask=(
                    ActionField(
                        "why",
                        _text("why", "Why"),
                        required=True,
                        max_length=240,
                    ),
                ),
            ),
            action(
                "release",
                _text("release_lot", "Release from quarantine"),
                "inventory.lot.quarantine",
                _later("controls", "release_lot"),
                confirm=_text("release_lot_confirm", "Release this lot?"),
            ),
        ),
    ),
    resource(StockReservation),
    resource(
        StockPostingAccounts,
        check=ledger_choice.guarded(
            StockPostingAccounts,
            (
                "stock_account",
                "cost_account",
                "intake_account",
                "adjustment_account",
                "difference_account",
            ),
        ),
        refusals=(ledger_choice.NEEDS_RIGHT,),
        asks_rights=lambda: (ledger_choice.RIGHT,),
    ),
    resource(
        OtherStock,
        changes=False,
        actions=tuple(
            action(
                code,
                _text(code, words),
                "inventory.other_stock.mark_usable",
                _field_mark(usable),
                confirm=_text(f"{code}_confirm", f"{words}?"),
                refusals=(_ITEM_ONLY,),
            )
            for code, words, usable in (
                ("for_field_work", "For field work", True),
                ("not_for_field_work", "Not for field work", False),
            )
        ),
    ),
    resource(
        StockDocument,
        lines=(
            resource(
                StockDocumentLine,
                computed=(
                    computed(
                        "counted_difference",
                        "Count difference",
                        _later("counting", "difference_column"),
                        type=ColumnType.DECIMAL,
                    ),
                ),
            ),
        ),
        create=creating(StockDocument),
        change=changing(StockDocument),
        # booking says a count's difference only to who may see costs
        asks_rights=lambda: ("inventory.cost.read",),
        saved_filters=(among("serial", _moved_with),),
        filter_words=(
            FilterSpec(
                "serial",
                _text("serial", "Serial number"),
                common=False,
                record="serial_number",
            ),
        ),
        actions=(
            action(
                "return_to_store",
                _text("return_to_store", "Return to store"),
                "inventory.stock_movement.change",
                _return,
                confirm=_text("return_confirm", "Prepare the return?"),
            ),
            action(
                "send",
                _text("send", "Send"),
                "inventory.stock_movement.book",
                _in_transit("send"),
                confirm=_text("send_confirm", "Send it on its way?"),
            ),
            action(
                "receive_rest",
                _text("receive_rest", "Receive the rest"),
                "inventory.stock_movement.change",
                _in_transit("receive_rest"),
                confirm=_text("receive_rest_confirm", "Prepare the arrival?"),
            ),
            action(
                "lost_on_the_way",
                _text("lost_on_the_way", "Lost on the way"),
                "inventory.stock_movement.change",
                _in_transit("lost_on_the_way"),
                confirm=_text("lost_confirm", "Prepare the write-off?"),
            ),
        ),
    ),
    resource(
        StockBalance,
        filter_words=tuple(
            FilterSpec(f"{of}_id", _text(of, word), record=of)
            for of, word in (("item", "Item"), ("warehouse", "Warehouse"))
        ),
        computed=(
            computed(
                "free",
                "Free",
                _later("free", "free_column"),
                type=ColumnType.DECIMAL,
            ),
        ),
    ),
    resource(StockLevel, tabs=("low",)),
    resource(
        StockDemand,
        changes=False,
        computed=(
            *(
                computed(code, label, _sold(f"{code}_column"), type=ColumnType.DECIMAL)
                for code, label in (
                    ("held", "Held"),
                    ("delivered", "Delivered"),
                    ("short", "Short"),
                    ("to_return", "To bring back"),
                )
            ),
            computed("waits", "Waits for", _sold("waits_column")),
        ),
        filter_words=(
            FilterSpec("order_id", _text("order", "Sales order"), record="order"),
        ),
        actions=(
            action(
                "reserve_again",
                _text("reserve_again", "Reserve again"),
                "inventory.reservation.manage",
                _sold("reserve_again"),
                confirm=_text("reserve_again_confirm", "Ask for the stock again?"),
            ),
            action(
                "prepare_delivery",
                _text("prepare_delivery", "Prepare delivery"),
                "inventory.stock_movement.change",
                _sold("prepare_delivery"),
                confirm=_text("prepare_delivery_confirm", "Prepare the issue?"),
            ),
            action(
                "release",
                _text("release", "Release"),
                "inventory.reservation.manage",
                _sold("release_action"),
                confirm=_text("release_confirm", "Free what is held?"),
            ),
        ),
    ),
    resource(
        MaterialRequest,
        lines=(
            resource(
                MaterialRequestLine,
                computed=(
                    computed("issued", "Issued", _issued, type=ColumnType.DECIMAL),
                    computed(
                        "returned", "Given back", _returned, type=ColumnType.DECIMAL
                    ),
                ),
            ),
        ),
        computed=(computed("waiting", "Waiting", _waiting),),
        actions=(
            action(
                "return_to_store",
                _text("return_to_store", "Return to store"),
                "inventory.stock_movement.change",
                _give_back,
                confirm=_text("return_confirm", "Prepare the return?"),
            ),
        ),
        filter_words=tuple(
            FilterSpec(f"{of}_id", _text(of, word), record=of)
            for of, word in (("visit", "Visit"), ("project", "Project"))
        ),
        create=naming_other_work(MaterialRequest, creating(MaterialRequest)),
        change=naming_other_work(MaterialRequest, changing(MaterialRequest)),
        asks_rights=rights_where_installed(other_work.FIND_RIGHT),
    ),
    resource(
        StoreRequest,
        lines=(
            # its Request box reads the request's rule, which asks who approves
            resource(StoreRequestLine, asks_rights=lambda: (STORE_APPROVE,)),
        ),
        create=store_request.create,
        creates_when=store_request.offered,
        ask=(_STORE_ASKED,),
        computed=(computed("waiting", "Their answer", store_request_waiting.column),),
        actions=(
            action(
                "choose_store",
                _text("choose_store", "Choose the store"),
                STORE_ASK,
                store_request.choose_store,
                ask=(_STORE_ASKED,),
                applies_to=lambda row: (
                    str(getattr(row.get("status"), "value", row.get("status")))
                    == "draft"
                ),
                unavailable=_text("only_draft", "Only a draft can be changed."),
            ),
        ),
        change=changing(StoreRequest),
        check=store_request.checked,
        sees_all=STORE_READ_ALL,
        own=store_request.own,
        filter_words=tuple(
            FilterSpec(f"{of}_id", _text(of, word), record=of)
            for of, word in (
                ("visit", "Visit"),
                ("ticket", "Ticket"),
                ("task", "Task"),
                ("project", "Project"),
            )
        ),
        # the last is asked by the task's own rule, which the Task box reads
        asks_rights=rights_where_installed(
            STORE_ASK, STORE_READ_ALL, STORE_APPROVE, "people.employee.end"
        ),
    ),
)

module = module_manifest(
    *_RESOURCES,
    code="inventory",
    version="0.3.0a1",
    core=False,
    short_code="inventory",
    migration_prefix="iv",
    migration_branch="inventory",
    tables=TENANT_TABLES,
    api_routers=(
        stock_share.router,
        store_request_share.router,
        store_request_answer_share.router,
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
    ),
    permissions=(
        PermissionSpec(
            code=stock_share.READ_SCOPE,
            description="Read items, stock and serials with a key.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=store_request_share.READ_SCOPE,
            description=(
                "Read with a key the requests sent to the store: their items, job "
                "numbers, the asker's staff id and the words typed."
            ),
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=store_request_answer_share.READ_SCOPE,
            description=(
                "Read with a key what became of the requests sent to this store: "
                "amounts, serial numbers, document numbers and reasons."
            ),
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=STORE_FOLLOW,
            description="A job finishes or refuses a request as was answered.",
            held_by_nobody=True,
        ),
        # cost: administrators, and whoever books stock; an organisation gives
        # it to its purchasing and finance roles
        PermissionSpec(
            code="inventory.cost.read",
            description="See and type what stock costs.",
            default_roles=("admin",),
        ),
        *(
            PermissionSpec(
                code=code,
                description=said,
                default_roles=("admin",),
                opens=(read, "inventory.cost.read"),
            )
            for code, said, read in (
                (
                    "inventory.stock_movement.approve",
                    "Approve a stock count.",
                    "inventory.stock_movement.read",
                ),
                (
                    "inventory.stock_movement.book",
                    "Book stock movements.",
                    "inventory.stock_movement.read",
                ),
                (
                    "inventory.stock_movement.change",
                    "Add and change stock movements.",
                    "inventory.stock_movement.read",
                ),
                (
                    "inventory.stock_movement_line.change",
                    "Add and change movement lines.",
                    "inventory.stock_movement_line.read",
                ),
            )
        ),
        *(
            PermissionSpec(
                code=code,
                description=said,
                default_roles=("admin",),
                opens=("inventory.store_request.read",),
            )
            for code, said in (
                (
                    STORE_ASK,
                    "Ask another application's store, and see and withdraw one's "
                    "own requests.",
                ),
                (STORE_READ_ALL, "See every request to the store."),
                (STORE_APPROVE, "Approve a request before it is sent."),
            )
        ),
        PermissionSpec(
            code="inventory.other_stock.mark_usable",
            description="Say which copied items are for field work.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="inventory.reservation.manage",
            description="Reserve stock, and cancel or expire a reservation.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="inventory.lot.quarantine",
            description="Hold back a lot from use, and release it.",
            default_roles=("admin",),
        ),
    ),
    commands=_COMMANDS,
    audit_actions=_COMMANDS,
    extension_points=(
        ExtensionPoint(
            NAMES_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("names", when="page", fails="leave_out", instead={}),
                Ask("choices", when="page", fails="leave_out", instead=()),
            ),
        ),
        ExtensionPoint(
            store_request.OWN_JOBS_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                # only narrows the store requests the viewer is shown
                Ask(
                    "of",
                    when="page",
                    fails="leave_out",
                    instead=None,
                    shown="asker:inventory.store_request",
                ),
            ),
        ),
        ExtensionPoint(
            "inventory.staff",
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # who asked, on the request made of theirs
            asks=(
                Ask("party_of", when="job", shown="asker:inventory.material_request"),
            ),
        ),
        ExtensionPoint(
            "inventory.purchase_drafts",
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("make", when="job", writes=True),
                Ask("note", when="job", writes=True),
                Ask("standing", when="job"),
                Ask("changed_since", when="job"),
            ),
        ),
        ExtensionPoint(
            other_stock.SOURCES_POINT,
            Partner,
            asks=(Ask("current", when="job", shown="nothing"),),
        ),
    ),
    links=(
        LinkRef("dotmac_inventory.purchase_link:module", ("inventory", "procurement")),
    ),
    works_with=(
        "accounting",
        "assets",
        "people",
        "pon_access",
        "procurement",
        "projects",
        "reporting",
        "sales",
        "ticketing",
        "work_orders",
    ),
    contributions=(
        Contribution("sales.line_work", Partner("inventory", _LineWork())),
        Contribution("projects.costs", Partner("inventory", _StockCost())),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution(
            "accounting.held_accounts", Partner("inventory", held_accounts.held)
        ),
        *(Contribution(REPORTS_POINT, r) for r in reports.REPORTS),
        receipt_booking.CONTRIBUTION,
        *customer_devices.CONTRIBUTIONS,
    ),
    event_handlers=tuple(
        EventHandlerSpec(
            event_type=event,
            name=f"inventory.{task}",
            task=f"inventory:{task}",
            after_absence="nothing",
        )
        for event, task in (
            ("sales.order_line.sold.v1", "take_sold"),
            ("sales.order.cancelled.v1", "free_cancelled"),
            ("sales.order_line.cancelled.v1", "free_cancelled_line"),
        )
    ),
    tasks=tuple(
        TaskSpec(
            code=code,
            handler=f"dotmac_inventory.sold:{code}",
            args_model=args,
            safe_to_repeat=True,  # one demand and one reservation per line
            # sold and cancelled of one order never run side by side
            concurrency_key="inventory.order:{order_id}",
            permissions=("inventory.reservation.manage",),
            description=description,
        )
        for code, args, description in (
            ("take_sold", SoldLineArgs, "Reserve stock for a sold line."),
            ("free_cancelled", CancelledArgs, "Free what a cancelled order held."),
            (
                "free_cancelled_line",
                CancelledArgs,
                "Free what a cancelled order line held.",
            ),
        )
    ),
    setting_domains=(AREA,),
    health_sections=(store_request_waiting.SECTION,),
    settings_pages=(
        SettingsPageSpec(
            code="inventory.holds",
            title=_text("page_holds", "Stock held for orders"),
            group="stock",
            order=10,
            fields=(
                *(
                    SettingsField(
                        AREA,
                        s.key,
                        "switch" if s.value_type == "boolean" else "number",
                        section="holds",
                        guards=s.key
                        in (
                            "count_needs_approval",
                            "count_approval_above",
                            "count_second_person",
                        ),
                        checks=_SETTING_CHECKS.get(s.key),
                    )
                    for s in SPECS
                ),
                SettingsField(
                    AREA,
                    MONTH_MOVEMENTS.key,
                    "choice",
                    section="month",
                    checks=(("inventory.stock_movement.book",),),
                    guards=True,
                ),
            ),
            sections=(
                SettingsSection("holds", _text("section_holds", "Holds")),
                SettingsSection("month", _text("section_month", "Month end")),
            ),
            search=("reservation", "hold", "stock"),
            read="inventory.reservation.manage",
            manage="inventory.reservation.manage",
        ),
        SettingsPageSpec(
            code="inventory.store_requests",
            title=_text("page_store_requests", "Requests to another store"),
            group="stock",
            order=20,
            fields=tuple(
                SettingsField(
                    AREA,
                    s.key,
                    "switch" if s.value_type == "boolean" else "text",
                    section="store_requests",
                    guards=s.key
                    in ("store_request_approve_buy", "store_request_approve_material"),
                    checks=_SETTING_CHECKS.get(s.key),
                )
                for s in STORE_SPECS
            ),
            sections=(
                SettingsSection(
                    "store_requests",
                    _text("section_store_requests", "Asking"),
                ),
            ),
            search=("request", "store", "buy"),
            read="inventory.warehouse.change",
            manage="inventory.warehouse.change",
        ),
    ),
    settings_groups=(SettingsGroup("stock", _text("group_stock", "Stock"), order=61),),
    relations=(
        RelationSpec(
            key="piece_history",
            label=_text("history", "Movements of this piece"),
            of="serial_number",
            list_code="inventory.stock_movement",
            filter="serial",
        ),
        RelationSpec(
            key="ordered_stock",
            label=_text("ordered_stock", "Stock"),
            of="order",
            list_code="inventory.stock_demand",
            filter="order_id",
        ),
        *(
            RelationSpec(
                key=f"stock_{of}",
                label=_text("stock_on_hand", "Stock on hand"),
                of=of,
                list_code="inventory.stock_balance",
                filter=f"{of}_id",
            )
            for of in ("item", "warehouse")
        ),
        *(
            RelationSpec(
                key=f"material_requests_{of}",
                label=_text("material_requests", "Material requests"),
                of=kind,
                list_code="inventory.material_request",
                filter=f"{of}_id",
            )
            for of, kind in (
                ("visit", "visit"),
                ("project", "project"),
            )
        ),
        # the requests to another store, on the job they were made for
        *(
            RelationSpec(
                key=f"store_requests_{of}",
                label=_text("page_store_requests", "Requests to another store"),
                of=of,
                list_code="inventory.store_request",
                filter=f"{of}_id",
            )
            for of in ("visit", "ticket", "task", "project")
        ),
    ),
    datasets=reports.DATASETS,
    record_buttons=(
        *(
            RecordButton(
                key=f"material_request_{of}",
                label=_text("ask_material", "Ask for material"),
                of=kind,
                list_code="inventory.material_request",
                action="create",
                filter=f"{of}_id",
            )
            for of, kind in (
                ("visit", "visit"),
                ("project", "project"),
            )
        ),
        *(
            RecordButton(
                key=f"store_request_{of}",
                label=_text("ask_the_store", "Ask the store"),
                of=of,
                list_code="inventory.store_request",
                action="create",
                filter=f"{of}_id",
            )
            for of in ("visit", "ticket", "task", "project")
        ),
    ),
    jobs=(
        JobSpec(
            code="inventory.other_stock_current",
            handler="dotmac_inventory.other_stock:run_other_stock_current",
            plane="tenant",
            interval_seconds=300,
            description="Mark another application's stock that is no longer current.",
        ),
        JobSpec(
            code="inventory.stock_share",
            handler="dotmac_inventory.stock_share:job",
            plane="tenant",
            interval_seconds=300,
            description="Keep the stock list other applications read.",
        ),
        JobSpec(
            code="inventory.store_request_share",
            handler="dotmac_inventory.store_request_share:job",
            plane="tenant",
            interval_seconds=300,
            description="Keep the list of requests sent to another store.",
        ),
        JobSpec(
            code="inventory.store_requests_taken",
            handler="dotmac_inventory.store_request_taken:job",
            plane="tenant",
            interval_seconds=300,
            description=(
                "Make material requests and draft purchase requests of what "
                "another application asked."
            ),
            mode="own_session",
            permissions=(
                "inventory.material_request.submit",
                "inventory.material_request.cancel",
            ),
        ),
        JobSpec(
            code="inventory.store_request_follow",
            handler="dotmac_inventory.store_request_follow:job",
            plane="tenant",
            interval_seconds=300,
            description="Finish or refuse a request as was answered.",
            mode="own_session",
            permissions=(STORE_FOLLOW,),
        ),
        JobSpec(
            code=LEVELS_JOB,
            handler="dotmac_inventory.levels:levels_job",
            plane="tenant",
            interval_seconds=86_400,
            max_interval_seconds=86_400,
            description="Mark the stock that is low.",
        ),
        JobSpec(
            code="inventory.match_requests",
            handler="dotmac_inventory.requests:requests_job",
            plane="tenant",
            interval_seconds=300,
            description=(
                "Prepare the issue of what has arrived; book confirmed issues and "
                "transfers that waited the set hours; mark requests issued."
            ),
            permissions=("inventory.stock_movement.book",),
        ),
        JobSpec(
            code="inventory.reserve_sold",
            handler="dotmac_inventory.sold:reserve_job",
            plane="tenant",
            interval_seconds=300,
            description="Reserve what is still short of what was sold.",
            permissions=("inventory.reservation.manage",),
        ),
    ),
    words=(
        _text("take_back", "Came back"),
        _text("condition", "Condition"),
        _text("checked", "Checked"),
        _text("repaired", "Repaired"),
        _text("thrown_away", "Thrown away"),
        _text("thrown_away_confirm", "Record it as thrown away?"),
        _text("sent_back", "Sent back to the supplier"),
        _text(
            "sent_back_confirm",
            "Record it as sent back? Receive a replacement at cost 0.",
        ),
        _text("history", "Movements of this piece"),
        _text("serial", "Serial number"),
        _text("ask_material", "Ask for material"),
        _text("ask_the_store", "Ask the store"),
        _text("ticket", "Ticket"),
        _text("task", "Task"),
        _text("quarantine", "Quarantine"),
        _text("why", "Why"),
        _text("release_lot", "Release from quarantine"),
        _text("release_lot_confirm", "Release this lot?"),
        _text("make_default", "Make default"),
        _text("make_default_confirm", "Make this the default?"),
        _text("use_for_transit", "Hold goods on the way here"),
        _text("use_for_transit_confirm", "Use for goods on the way?"),
        _text("stop_transit", "Stop holding goods on the way"),
        _text("stop_transit_confirm", "Stop using it for that?"),
        _text("visit", "Visit"),
        _text("project", "Project"),
        _text("material_requests", "Material requests"),
        _text("return_to_store", "Return to store"),
        _text("return_confirm", "Prepare the return?"),
        _text("send", "Send"),
        _text("send_confirm", "Send it on its way?"),
        _text("receive_rest", "Receive the rest"),
        _text("receive_rest_confirm", "Prepare the arrival?"),
        _text("lost_on_the_way", "Lost on the way"),
        _text("lost_confirm", "Prepare the write-off?"),
        _text("count_sheet", "Start a count"),
        _text("count_sheet_confirm", "Prepare a count sheet?"),
        _text("prepare_delivery", "Prepare delivery"),
        _text("prepare_delivery_confirm", "Prepare the issue?"),
        _text("release", "Release"),
        _text("release_confirm", "Free what is held?"),
        _text("stock_on_hand", "Stock on hand"),
        _text("item", "Item"),
        _text("warehouse", "Warehouse"),
        *audit_words(
            {
                "inventory.reservation.reserve": "Stock reserved",
                "inventory.stock_movement.difference": "Stock difference booked",
                "inventory.serial_number.checked": "Returned piece checked",
                "inventory.serial_number.broken": "Piece came back broken",
                "inventory.serial_number.thrown_away": "Broken piece thrown away",
                "inventory.serial_number.lost": "Piece not coming back",
                "inventory.serial_number.sent_back": "Broken piece sent to supplier",
                "inventory.reservation.cancel": "Reservation cancelled",
                "inventory.reservation.expire": "Reservation expired",
                "stock_reservations": "Stock reservation",
                "inventory.material_request.submit": "Material request submitted",
                "inventory.material_request.approve": "Material request approved",
                "inventory.material_request.send_back": "Material request sent back",
                "inventory.material_request.fulfil": "Material request issued",
                "inventory.material_request.reopen": "Material request opened again",
                "inventory.material_request.cancel": "Material request cancelled",
                "inventory.material_request.take_back": "Material request taken back",
                "inventory.material_request.ask_to_buy": "Asked to buy what is short",
                "inventory.store_request.choose_store": "Store of a request chosen",
                "inventory.store_request.submit": "Request to the store submitted",
                "inventory.store_request.send": "Request sent to the store",
                "inventory.store_request.approve": "Request to the store approved",
                "inventory.store_request.send_back": "Request to the store sent back",
                "inventory.store_request.withdraw": "Request to the store withdrawn",
                "inventory.store_request.ask_withdraw": "Withdrawal asked of the store",
                "inventory.store_request.withdrawn_there": (
                    "Request withdrawn at the store"
                ),
                "inventory.store_request.goes_on": "Request not withdrawn at the store",
                "inventory.store_request.finish": "Request finished at the store",
                "inventory.store_request.reopen": "Request open again at the store",
                "inventory.store_request.refuse": "Request refused by the store",
            }
        ),
    ),
    # The order issuing has always locked in.
    lock_order=(
        "store_requests",
        "store_request_lines",
        "material_requests",
        "material_request_lines",
        "stock_levels",
        "stock_documents",
        "stock_document_lines",
        "items",
        "warehouses",
        "lots",
        "serials",
        "stock_balances",
        "stock_reservations",
        "lot_balances",
        "stock_movements",
        "movement_serials",
        "stock_posting_accounts",
    ),
    money_tables=(
        MoneyTable("material_requests", "open", writers=("forms",), kind="quantity"),
        MoneyTable("stock_demands", "open", writers=("forms",), kind="quantity"),
        MoneyTable(
            "sale_cancellations",
            "reference",
            reason="ids of what was cancelled; no quantity",
            kind="reference",
        ),
        MoneyTable(
            "material_request_lines", "open", writers=("forms",), kind="quantity"
        ),
        MoneyTable("store_requests", "open", writers=("forms",), kind="quantity"),
        MoneyTable("store_request_lines", "open", writers=("forms",), kind="quantity"),
        MoneyTable(
            "store_request_shares",
            "reference",
            reason="what another application may read of a request; nothing moves",
            kind="reference",
        ),
        MoneyTable(
            "store_request_answer_shares",
            "reference",
            reason="what the asking application may read; nothing moves",
            kind="reference",
        ),
        MoneyTable(
            "store_requests_taken",
            "reference",
            reason="what another application asked; nothing is moved",
            kind="reference",
        ),
        MoneyTable(
            "stock_documents",
            "open",
            writers=("forms", "intake"),
            kind="quantity",
        ),
        MoneyTable(
            "stock_document_lines",
            "open",
            writers=("forms", "intake"),
            kind="quantity",
        ),
        MoneyTable("items", "open", writers=("forms",), kind="money"),
        MoneyTable(
            "warehouses", "reference", reason="places, no quantity", kind="reference"
        ),
        MoneyTable(
            "return_conditions",
            "reference",
            reason="the company's words for a returned piece; no amount",
            kind="reference",
        ),
        MoneyTable(
            "stock_posting_accounts",
            "reference",
            reason="which accounts stock is booked to; no amount",
            kind="reference",
        ),
        MoneyTable(
            "lots",
            "open",
            writers=("quarantine", "release_lot"),
            kind="money",
        ),
        # Written by booking a stock document and by holding only.
        # copies of stock: kept by a job here, and by the flow of another app
        MoneyTable("stock_shares", "open", writers=("stock_share",), kind="quantity"),
        MoneyTable("other_stock", "open", writers=("other_stock",), kind="quantity"),
        MoneyTable("serials", "road", kind="quantity"),
        MoneyTable("stock_balances", "road", kind="quantity"),
        MoneyTable("lot_balances", "road", kind="quantity"),
        MoneyTable(
            "stock_reservations", "open", writers=("reserve_again",), kind="quantity"
        ),
        # The sum of these is the quantity on hand: written by the road only.
        MoneyTable("stock_movements", "road", kind="log"),
        MoneyTable("movement_serials", "road", kind="log"),
        # Kept history: the value on a day is a report from the movements.
        MoneyTable("valuation_snapshots", "road", kind="log"),
    ),
)

__all__ = ["module"]
