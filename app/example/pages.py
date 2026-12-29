"""One example of each declared page type, over modules already there.

Declarations only, and one command adapter: the pages are drawn by the staff
workspace. Stateless, and composed in the example company alone."""

from __future__ import annotations

from collections.abc import Mapping

from dotmac_customers import commands as customer_commands
from dotmac_customers.contracts import (
    AccountStatus,
    CustomerError,
    FieldTooLong,
    OpenPersonAccount,
)
from dotmac_expenses.models import ExpenseClaim
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import desc, equals, field, query_dataset
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.page_types import (
    Bars,
    Card,
    Dashboard,
    Latest,
    MapLayer,
    MapPage,
    Planning,
    Report,
    Step,
    Steps,
    StepsRefused,
    nav_item,
    page_slot,
)
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.settings_pages import SettingsExempt
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter

from app.example.visits import planning_away, planning_people


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"example_pages.{key}", default)


CUSTOMERS = Dashboard(
    code="example_pages.customers",
    title=_word("customers", "Customers today"),
    address="/example/customers",
    read="customers.read",
    parts=(
        Card(
            "active",
            _word("active", "Active customers"),
            "customers.list",
            {"status": AccountStatus.ACTIVE.value},
        ),
        Card(
            "suspended",
            _word("suspended", "Suspended customers"),
            "customers.list",
            {"status": AccountStatus.SUSPENDED.value},
        ),
        Bars("status", _word("status", "By status"), "customers.list", "status"),
        Latest("latest", _word("latest", "Newest customers"), "customers.list"),
    ),
)

FILES = Report(
    code="example_pages.files",
    title=_word("files", "Stored files"),
    address="/example/files",
    read="files.files.read",
    data="files.file",
    columns=("name", "use", "type", "size", "state", "uploaded_at"),
    filters=("use", "state"),
    totals=("size",),
)

_CLAIMS_READ = "example_pages.claims.read"
_CLAIMS_EXPORT = "example_pages.claims.export"
_SHOWN = Use.LIST | Use.FILE

#: Money in several currencies, to show totals that are never added together.
CLAIM_DATA = query_dataset(
    code="example_pages.claims",
    label="Claims by period",
    permission=_CLAIMS_READ,
    model=ExpenseClaim,
    organisation=ExpenseClaim.tenant_id,
    key="id",
    every_reader_sees_all=True,
    fields=(
        field("id", ExpenseClaim.id, "Id"),
        field("reference", ExpenseClaim.reference, "Reference", uses=_SHOWN),
        field("claim_date", ExpenseClaim.claim_date, "Date", uses=_SHOWN | Use.SORT),
        field("status", ExpenseClaim.status, "Status", uses=_SHOWN | Use.FILTER),
        field("currency", ExpenseClaim.currency_code, "Currency", uses=_SHOWN),
        field(
            "claimed",
            ExpenseClaim.total_claimed_amount,
            "Claimed",
            type=ColumnType.MONEY,
            uses=_SHOWN,
        ),
    ),
    filters=(equals("status"),),
    order=(desc("claim_date"),),
    currencies={"claimed": "currency"},
    period=ExpenseClaim.claim_date,
    export_permission=_CLAIMS_EXPORT,
)

CLAIMS = Report(
    code="example_pages.expenses",
    title=_word("claims", "Claims by period"),
    address="/example/claims",
    read=_CLAIMS_READ,
    data="example_pages.claims",
    columns=("reference", "claim_date", "status", "currency", "claimed"),
    filters=("status",),
    totals=("claimed",),
)

_REFUSED = _word("customer_refused", "The customer could not be added.")


def _add_customer(ctx: ListContext, values: Mapping[str, str]) -> None:
    try:
        customer_commands.open_customer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor_party_id=ctx.actor.id,
            command=OpenPersonAccount(
                values["first_name"],
                values["last_name"],
                values.get("segment") or None,
                values.get("notes") or None,
            ),
        )
    except (CustomerError, FieldTooLong) as exc:
        raise StepsRefused(_REFUSED) from exc


NEW_CUSTOMER = Steps(
    code="example_pages.new_customer",
    title=_word("new_customer", "New customer in steps"),
    address="/example/new-customer",
    read="customers.manage",
    steps=(
        Step(
            "person",
            _word("person", "Person"),
            (
                ActionField(
                    "first_name", _word("first_name", "First name"), required=True
                ),
                ActionField(
                    "last_name", _word("last_name", "Last name"), required=True
                ),
            ),
        ),
        Step(
            "more",
            _word("more", "Details"),
            (
                ActionField("segment", _word("segment", "Segment"), max_length=40),
                ActionField(
                    "notes", _word("notes", "Notes"), "textarea", max_length=2000
                ),
            ),
        ),
    ),
    finish=_add_customer,
)

NETWORK_MAP = MapPage(
    code="example_pages.network_map",
    title=_word("network_map", "Network map"),
    address="/example/network-map",
    read="network_inventory.network_site.read",
    layers=(
        MapLayer(
            "sites",
            _word("sites", "Sites"),
            "network_inventory.network_site",
            "info",
        ),
        MapLayer(
            "points",
            _word("fibre_points", "Fibre points"),
            "fiber_plant.fibre_point",
        ),
        MapLayer(
            "cables",
            _word("cables", "Cables"),
            "fiber_plant.cable",
            "positive",
        ),
        MapLayer(
            "areas",
            _word("coverage_areas", "Coverage areas"),
            "qualification.coverage_area",
            "warning",
        ),
    ),
)

VISIT_PLANNING = Planning(
    code="example_pages.visit_planning",
    title=_word("visit_planning", "Visit planning"),
    address="/example/visit-planning",
    read="work_orders.visit.read",
    list_code="work_orders.visit",
    start="scheduled_start",
    who="installer_id",
    end="scheduled_end",
    actions=("plan", "move"),
    shown=("held_why", "public_id", "title", "status", "address"),
    waiting=({"status": "draft"}, {"status": "offered"}),
    left_out=({"status": "canceled"},),
    people=planning_people,
    away=planning_away,
)

_PAGES = (CUSTOMERS, FILES, CLAIMS, NEW_CUSTOMER, NETWORK_MAP, VISIT_PLANNING)
router = APIRouter(tags=["web"])
for _page in _PAGES:
    page_slot(router, _page)

module = ModuleManifest(
    code="example_pages",
    version="0.1.0a1",
    core=False,
    dependencies=(
        "customers",
        "expenses",
        "fiber_plant",
        "files",
        "network_inventory",
        "qualification",
        "staff_workspace",
        "work_orders",
    ),
    datasets=(CLAIM_DATA,),
    permissions=(
        PermissionSpec(_CLAIMS_READ, "See the claims", default_roles=("admin",)),
        PermissionSpec(_CLAIMS_EXPORT, "Export the claims", default_roles=("admin",)),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(router,),
            pages=tuple(page.web_page for page in _PAGES),
            navigation=tuple(
                nav_item(page, order=200 + place) for place, page in enumerate(_PAGES)
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    column_catalogues=(CUSTOMERS.catalogue,),
    settings_exempt=(
        SettingsExempt("wording", "example_pages.words", "words_page"),
        SettingsExempt("wording", "example_pages.customers.columns", "person_choice"),
    ),
)
