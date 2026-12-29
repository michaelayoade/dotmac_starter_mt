"""The tenant-only module declaration for durable assets."""

from typing import Any

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import LinkRef, MoneyTable
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.report_declarations import (
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
    Total,
)
from dotmac_kernel.retiring import retiring
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.wording import audit_words
from sqlalchemy import false

from dotmac_assets import forms, held_accounts, sale, yearly
from dotmac_assets import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_assets.booking_plan import SURFACE as BOOKING_PLAN
from dotmac_assets.books import create_opening, create_valuation
from dotmac_assets.count_books import AGAINST_BOOKS
from dotmac_assets.lower_cost import LOWER_COST
from dotmac_assets.models import (
    TENANT_TABLES,
    Asset,
    AssetBook,
    AssetCategory,
    AssetCount,
    AssetCountLine,
    AssetDisposal,
    AssetHandout,
    AssetMaintenance,
    AssetValuation,
    BookKind,
    BookOpening,
    BookTerm,
    Vehicle,
    VehicleBooking,
    VehicleFuel,
    VehicleIncident,
    VehiclePaper,
    VehicleService,
    WriteOffRun,
)
from dotmac_assets.month import MONTH_ITEMS, MONTH_WRITE_OFF
from dotmac_assets.settings import (
    AUTOMATIC_WRITE_OFF,
    DISPOSAL_BANK_ACCOUNT,
    DISPOSAL_OWED_ACCOUNT,
    DISPOSAL_SALE_ACCOUNT,
    DISPOSAL_SALE_TAX,
    LEAVING_MONTH,
    MOST_MONTHS_BACK,
    PAPER_REMINDER_DAYS,
    PROOF_NEEDED,
    SECOND_PERSON_BOOKING,
    SECOND_PERSON_DISPOSAL,
    SECOND_PERSON_WRITE_OFF,
    SERVICE_REMINDER_DAYS,
    TRACKING_KEEP_DAYS,
    TRACKING_ON,
    TRACKING_OUTSIDE_HOURS,
    TRACKING_STOP_MINUTES,
    VALUES_ON,
    WRITE_OFF_FAULTY,
    WRITE_OFF_IN_STORE,
    WRITE_OFF_OUT_OF_SERVICE,
    WRITE_OFF_UNDER_REPAIR,
    values_kept,
)
from dotmac_assets.tax_years import YEARS
from dotmac_assets.trips import book_vehicle
from dotmac_assets.used_up import (
    FIGURES,
    WITHOUT_THE_BOOK,
    WRITTEN_OFF_FILTER,
    WRITTEN_OFF_FILTER_WORDS,
    WRITTEN_OFF_IN_FULL,
)
from dotmac_assets.vehicle_costs import (
    COSTS_SECTION,
    VEHICLE_COSTS_POINT,
    driven_by,
)
from dotmac_assets.vehicle_positions import (
    POSITIONS_SECTION,
    VEHICLE_POSITIONS_POINT,
)
from dotmac_assets.words import (
    DISPOSAL_TITLE,
    GROUP_TITLE,
    PAGE_TITLE,
    VEHICLE_TITLE,
    WORDS,
    WRITE_OFF_TITLE,
)

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(["month_write_off", "write_off.most_months_back"])

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "month_write_off": (("accounting.period.close",),),
    "proof_needed": (
        ("assets.asset.cost",),
        ("assets.valuation.book",),
        ("assets.book_opening.confirm",),
    ),
    "second_person.disposal": (("assets.disposal.approve",),),
    "second_person.vehicle_booking": (("assets.vehicle_booking.approve",),),
    "second_person.write_off": (("assets.write_off.change", "assets.write_off.book"),),
    "write_off.most_months_back": (("assets.asset.use",),),
    "write_off.while_in_store": (),
    "write_off.while_faulty": (),
    "write_off.while_under_repair": (),
    "write_off.while_out_of_service": (),
    "write_off.leaving_month": (),
    "write_off.automatic": (),
    "values.on": (),
    "tracking.read_positions": (),
    "tracking.outside_working_hours": (),
    "tracking.keep_days": (),
    "tracking.trip_ends_after_minutes": (),
    "disposal.bank_account_id": (),
    "disposal.owed_account_id": (),
    "disposal.sale_account_id": (),
    "disposal.sale_tax_category": (),
    "vehicle_paper.reminder_days": (),
    "vehicle_service.reminder_days": (),
}

_CODE = "assets"
_STEPPED = (
    Asset,
    AssetBook,
    AssetMaintenance,
    AssetDisposal,
    WriteOffRun,
    AssetValuation,
    BookOpening,
    Vehicle,
    VehicleIncident,
    VehicleBooking,
    AssetCount,
    AssetCountLine,
    AssetHandout,
)
#: Command and audit names, each with what the history calls it.
_NAMES = {
    name: f"{step.label}: {model.__kind__.name}"
    for model in _STEPPED
    for name, step in zip(
        names_of(_CODE, model), model.__kind__.lifecycle.actions, strict=True
    )
}
_SETTINGS_READ = "assets.settings.read"
_SETTINGS_MANAGE = "assets.settings.manage"


def _own_request(db: Any, tenant_id: Any, person_id: Any) -> Any:
    if not resolve(db, SECOND_PERSON_DISPOSAL, tenant_id=tenant_id):
        return false()
    return AssetDisposal.requested_by_id == person_id


def _own_booking(db: Any, tenant_id: Any, person_id: Any) -> Any:
    if not resolve(db, SECOND_PERSON_BOOKING, tenant_id=tenant_id):
        return false()
    return VehicleBooking.person_id == person_id


def _money(table: str, kind: str, *writers: str) -> MoneyTable:
    return MoneyTable(table, "open", writers=writers, kind=kind)


def _right(code: str, text: str, *roles: str) -> PermissionSpec:
    if roles:
        return PermissionSpec(code=code, description=text, default_roles=roles)
    # With no role named nobody holds it until an administrator gives it (as
    # the kernel does for export and import).
    return PermissionSpec(code=code, description=text, held_by_nobody=True)


#: Ready-made reports this module ships.
_REPORTS = (
    ReportDefinition(
        "assets.by_status",
        "Assets by status",
        ReportShape("assets.asset", group_by=("state",)),
        dashboard="assets",
    ),
    ReportDefinition(
        "assets.disposals_by_status",
        "Disposals by status",
        ReportShape("assets.disposal", group_by=("status",)),
    ),
    ReportDefinition(
        "assets.write_off_by_month",
        "Write-off by month",
        ReportShape("assets.write_off", group_by=("month",), totals=(Total("total"),)),
        dashboard="assets",
    ),
)

#: Listed apart: a section holds twenty settings at most.
_DISPOSAL = (
    DISPOSAL_BANK_ACCOUNT,
    DISPOSAL_OWED_ACCOUNT,
    DISPOSAL_SALE_ACCOUNT,
    DISPOSAL_SALE_TAX,
    SECOND_PERSON_DISPOSAL,
)


def _roles() -> dict[str, Any]:
    # late: the books are importable once the places assets links to are declared
    from dotmac_assets.books import catalogue_data

    return catalogue_data()


module = module_manifest(
    resource(
        Asset,
        create=forms.new_asset,
        changes=False,
        computed=(WRITTEN_OFF_IN_FULL,),
        saved_filters=(WRITTEN_OFF_FILTER,),
        filter_words=(WRITTEN_OFF_FILTER_WORDS,),
        actions=(LOWER_COST,),
    ),
    resource(AssetMaintenance, create=forms.plan_maintenance),
    resource(
        AssetDisposal,
        create=forms.ask_disposal,
        changes=False,
        ask=(forms.INTO,),
        actions=(sale.MAKE_INVOICE,),
        asks_rights=sale.rights,
        # another person approves only where the company says so
        others_decide={"approve": _own_request},
    ),
    resource(
        WriteOffRun,
        create=forms.prepare_run,
        creates_when=values_kept,
        changes=False,
    ),
    resource(AssetCategory),
    resource(
        BookKind,
        computed=(WITHOUT_THE_BOOK, FIGURES),
        check=yearly.check_kind,
        actions=(yearly.CONFIRM_FIGURES,),
    ),
    resource(
        BookOpening, create=create_opening, creates_when=values_kept, changes=False
    ),
    resource(BookTerm, check=yearly.check_term, actions=retiring(BookTerm)),
    resource(
        Vehicle,
        sections=(COSTS_SECTION, POSITIONS_SECTION),
        asks_rights=rights_where_installed("expenses.claims.approve"),
    ),
    resource(VehicleFuel),
    resource(VehiclePaper),
    resource(VehicleService),
    resource(VehicleIncident),
    resource(
        VehicleBooking,
        create=book_vehicle,
        changes=False,
        # another person approves only where the company says so
        others_decide={"approve": _own_booking},
    ),
    resource(AssetCount, sections=(AGAINST_BOOKS,)),
    resource(AssetValuation, create=create_valuation, creates_when=values_kept),
    resource(AssetCountLine),
    resource(AssetHandout, changes=False),
    code=_CODE,
    # who reports an incident and whom a vehicle is booked for are people
    # picked from party: those records can't be made without it
    dependencies=("party",),
    #: Books through the ledger and lists its accounts where it is there.
    works_with=("accounting", "reporting", "tax"),
    links=(
        # An asset is sold on an invoice, where billing runs too.
        LinkRef("dotmac_assets.billing_link:module", ("assets", "billing")),
        # A faulty asset is followed up, where escalations run.
        LinkRef(
            "dotmac_assets.escalation_link:module",
            ("assets", "operational_escalations"),
        ),
        # what a leaver still holds, for "To hand over"
        LinkRef("dotmac_assets.people_care_link:module", ("people", "assets")),
    ),
    own_choices=(Partner("assets.vehicle", driven_by),),
    extension_points=(
        # the page asks each giver's own right of who reads it
        ExtensionPoint(
            VEHICLE_COSTS_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(Ask("totals", when="page", shown="own_right"),),
        ),
        ExtensionPoint(
            sale.SALE_INVOICE_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("draft", when="save", writes=True),
                Ask("currency", when="save"),
                Ask("has_draft", when="save"),
                Ask("open_draft", when="save"),
                Ask("figures", when="save"),
                Ask("numbered", when="save"),
                Ask("rights", when="page"),
                Ask("accounts", when="page"),
                Ask("accounts_named", when="save"),
                Ask("accounts_find", when="page"),
                Ask("accounts_more", when="page"),
            ),
        ),
        ExtensionPoint(
            VEHICLE_POSITIONS_POINT,
            Partner,
            # who sees: unsaid; the section's right is the asker's own
            asks=(Ask("lines", when="page"),),
        ),
    ),
    contributions=(
        Contribution("accounting.posting_books", Partner("assets", _roles)),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution("accounting.held_accounts", Partner("assets", held_accounts.held)),
        Contribution(
            "tax.asset_years",
            Partner("assets", YEARS),
            lets_see=LetsSee(
                (
                    "assets.asset.code",
                    "assets.asset_book.currency_code",
                    "assets.book_kind.name",
                ),
                "Who reads tax's yearly page sees which asset each line is.",
            ),
        ),
        *(Contribution(REPORTS_POINT, r) for r in _REPORTS),
    ),
    web_surfaces=(BOOKING_PLAN,),
    version="0.1.0a1",
    core=False,
    short_code="assets",
    migration_prefix="as",
    migration_branch="assets",
    tables=TENANT_TABLES,
    requires=(
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
    ),
    commands=tuple(_NAMES),
    audit_actions=tuple(_NAMES),
    words=(
        *WORDS,
        forms.INTO_LABEL,
        forms.INTO_BANK,
        forms.INTO_OWED,
        forms.INTO_SALE,
        *audit_words(_NAMES),
    ),
    money_tables=(
        _money("assets", "quantity", "create_asset", "move_asset", "assign_asset"),
        _money("asset_assignments", "log", "assign_asset", "end_assignment"),
        _money("asset_maintenance", "log", "schedule_maintenance"),
        _money("asset_disposals", "money", "request_disposal"),
        _money("asset_lifecycle_events", "log", "create_asset", "move_asset"),
        # the sum that stays is a company's figure, kept by its own page
        _money("asset_book_terms", "quantity", "dotmac_assets"),
        _money("asset_books", "money", "record_cost", "dotmac_assets"),
        _money("write_off_runs", "money", "prepare_write_off_run"),
        _money("write_off_lines", "money", "prepare_write_off_run"),
        _money("asset_valuations", "money", "create_valuation"),
        _money("asset_cost_changes", "money", "dotmac_assets"),
        _money("asset_disposal_books", "money", "dotmac_assets"),
        _money("asset_book_openings", "money", "dotmac_assets"),
        _money("vehicles", "log", "create_vehicle", "dotmac_assets"),
        _money("vehicle_fuel", "log", "dotmac_assets"),
        _money("vehicle_incidents", "log", "dotmac_assets"),
        _money("vehicle_bookings", "log", "dotmac_assets"),
        _money("asset_counts", "log", "create_count"),
        _money("asset_count_lines", "log", "mark_line"),
        _money("asset_handouts", "log", "assign_asset", "dotmac_assets"),
    ),
    lock_order=(
        "asset_disposals",
        "write_off_runs",
        "asset_valuations",
        "asset_book_openings",
        "asset_maintenance",
        "assets",
        "asset_books",
        "asset_assignments",
        "vehicle_incidents",
        "vehicle_bookings",
        "vehicles",
        "asset_counts",
        "asset_count_lines",
        "write_off_lines",
        "asset_cost_changes",
        "asset_disposal_books",
        "asset_handouts",
        "asset_lifecycle_events",
    ),
    permissions=(
        # Approving a disposal and taking one or a run back are given to nobody
        # until an administrator does.
        _right("assets.asset.use", "Put assets in use and hand them out.", "admin"),
        _right("assets.asset_handout.read", "See who has said they have it.", "admin"),
        _right("assets.asset_handout.change", "Open a hand-out record.", "admin"),
        _right("assets.asset.cost", "Record what an asset cost.", "admin"),
        _right("assets.vehicle_incident.read", "See vehicle incidents.", "admin"),
        _right("assets.vehicle_incident.change", "Keep vehicle incidents.", "admin"),
        _right("assets.vehicle.tracker", "Say which tracker a vehicle has.", "admin"),
        _right("assets.vehicle_position.read", "See where vehicles are.", "admin"),
        _right("assets.vehicle_booking.read", "See vehicle bookings.", "admin"),
        _right("assets.vehicle_booking.change", "Book vehicles.", "admin"),
        _right("assets.vehicle_booking.approve", "Approve vehicle bookings.", "admin"),
        _right("assets.count.run", "Run asset counts.", "admin"),
        _right("assets.disposal.approve", "Approve asset disposals."),
        _right("assets.disposal.reverse", "Reverse asset disposals."),
        _right("assets.write_off.reverse", "Reverse monthly write-off runs."),
        _right("assets.write_off.read", "See write-off runs.", "admin"),
        _right("assets.write_off.change", "Prepare write-off runs.", "admin"),
        _right("assets.write_off.book", "Book write-off runs.", "admin"),
        _right("assets.write_off.change_status", "Cancel write-off runs.", "admin"),
        _right("assets.valuation.read", "See value assessments.", "admin"),
        _right("assets.valuation.change", "Enter value assessments.", "admin"),
        _right("assets.valuation.book", "Book value assessments.", "admin"),
        _right("assets.valuation.change_status", "Cancel value assessments.", "admin"),
        _right("assets.valuation.reverse", "Reverse value assessments."),
        _right("assets.book_opening.read", "See book openings.", "admin"),
        _right("assets.book_opening.change", "Enter book openings.", "admin"),
        _right("assets.book_opening.confirm", "Confirm book openings.", "admin"),
        _right("assets.book_opening.change_status", "Cancel book openings.", "admin"),
        _right("assets.book_opening.reverse", "Reverse book openings."),
        _right(_SETTINGS_READ, "Read asset settings.", "admin"),
        _right(_SETTINGS_MANAGE, "Change asset settings.", "admin"),
    ),
    jobs=(
        JobSpec(
            code="assets.monthly_write_off",
            handler="dotmac_assets.writeoff_job:write_off_job",
            plane="tenant",
            interval_seconds=86_400,
            max_interval_seconds=86_400,
            description="Write off the month that ended, where switched on.",
            permissions=("assets.write_off.change", "assets.write_off.book"),
        ),
    ),
    setting_domains=(_CODE,),
    settings_pages=(
        SettingsPageSpec(
            code="assets.general",
            title=PAGE_TITLE,
            group=_CODE,
            fields=tuple(
                SettingsField(
                    str(spec.domain),
                    spec.key,
                    widget,
                    section="vehicles"
                    if spec is SECOND_PERSON_BOOKING
                    else "disposal"
                    if spec in _DISPOSAL
                    else "write_off",
                    guards=(spec in (SECOND_PERSON_DISPOSAL, SECOND_PERSON_BOOKING))
                    or spec.key in _GUARDED,
                    checks=_SETTING_CHECKS.get(spec.key),
                )
                for spec, widget in (
                    (WRITE_OFF_IN_STORE, "switch"),
                    (WRITE_OFF_FAULTY, "switch"),
                    (WRITE_OFF_UNDER_REPAIR, "switch"),
                    (WRITE_OFF_OUT_OF_SERVICE, "switch"),
                    (MONTH_WRITE_OFF, "choice"),
                    (LEAVING_MONTH, "choice"),
                    (MOST_MONTHS_BACK, "number"),
                    (AUTOMATIC_WRITE_OFF, "switch"),
                    (SECOND_PERSON_WRITE_OFF, "switch"),
                    (SECOND_PERSON_DISPOSAL, "switch"),
                    (SECOND_PERSON_BOOKING, "switch"),
                    (VALUES_ON, "switch"),
                    (PROOF_NEEDED, "switch"),
                    (TRACKING_ON, "switch"),
                    (TRACKING_OUTSIDE_HOURS, "switch"),
                    (TRACKING_KEEP_DAYS, "number"),
                    (TRACKING_STOP_MINUTES, "number"),
                    (DISPOSAL_BANK_ACCOUNT, "text"),
                    (DISPOSAL_OWED_ACCOUNT, "text"),
                    (DISPOSAL_SALE_ACCOUNT, "text"),
                    (DISPOSAL_SALE_TAX, "text"),
                    (PAPER_REMINDER_DAYS, "text"),
                    (SERVICE_REMINDER_DAYS, "text"),
                )
            ),
            sections=(
                SettingsSection("write_off", WRITE_OFF_TITLE),
                SettingsSection("disposal", DISPOSAL_TITLE),
                SettingsSection("vehicles", VEHICLE_TITLE),
            ),
            search=("asset", "depreciation", "disposal"),
            read=_SETTINGS_READ,
            manage=_SETTINGS_MANAGE,
        ),
    ),
    settings_groups=(SettingsGroup(_CODE, GROUP_TITLE, order=88),),
)

__all__ = ["module"]
