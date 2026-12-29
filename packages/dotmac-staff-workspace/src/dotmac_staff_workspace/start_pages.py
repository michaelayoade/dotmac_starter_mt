"""Ready starting pages for the work people do: support, finance, planners, sales.

Declared dashboards of figures the lists already give. A block shows only to who
may open its list, and is absent where the module is not installed. A company
gives each page's right to the roles it is for; a person keeps, on the page
itself, the blocks they want to see.
"""

from __future__ import annotations

from dotmac_kernel.page_types import Card, Dashboard, Latest, nav_item, page_slot
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import APIRouter

_OWNER = "staff_workspace"


def _words(key: str, text: str) -> LocalizedText:
    return LocalizedText(f"{_OWNER}.start.{key}", text)


def _card(key: str, text: str, list_code: str, **filters: str) -> Card:
    return Card(key, _words(key, text), list_code, filters)


def _latest(key: str, text: str, list_code: str, **filters: str) -> Latest:
    return Latest(key, _words(key, text), list_code, filters)


def _page(code: str, text: str, *parts: Card | Latest) -> Dashboard:
    return Dashboard(
        code=f"{_OWNER}.start_{code}",
        title=_words(f"page_{code}", text),
        address=f"/start/{code}",
        read=f"{_OWNER}.start_{code}",
        parts=parts,
    )


_TICKETS = "ticketing.ticket"

PAGES: tuple[Dashboard, ...] = (
    _page(
        "support",
        "Support",
        _card(
            "tickets_mine",
            "My open tickets",
            _TICKETS,
            running="open",
            assigned_to_id="me",
        ),
        _card(
            "tickets_unassigned",
            "Unassigned tickets",
            _TICKETS,
            running="open",
            holder="nobody",
        ),
        _card("tickets_open", "Open tickets", _TICKETS, running="open"),
        _latest(
            "tickets_next",
            "Waiting for a holder",
            _TICKETS,
            running="open",
            holder="nobody",
        ),
    ),
    _page(
        "finance",
        "Money to approve and pay",
        _card(
            "bills_waiting",
            "Supplier bills waiting",
            "payables.supplier_bill",
            status="waiting",
        ),
        _card(
            "payments_to_make",
            "Payments to make",
            "payables.supplier_payment",
            status="approved",
        ),
        _card(
            "claims_to_decide",
            "Expense claims handed in",
            "expenses.claims",
            status="submitted",
        ),
        _card(
            "claims_approved",
            "Expense claims approved",
            "expenses.claims",
            status="approved",
        ),
        _card(
            "advances_approved",
            "Advances to pay out",
            "expenses.advances",
            status="approved",
        ),
        _latest(
            "bills_next", "Bills waiting", "payables.supplier_bill", status="waiting"
        ),
    ),
    _page(
        "planners",
        "Planning",
        _card("visits_draft", "Visits to plan", "work_orders.visit", status="draft"),
        _card(
            "visits_scheduled",
            "Visits planned",
            "work_orders.visit",
            status="scheduled",
        ),
        _card(
            "visits_in_progress",
            "Visits under way",
            "work_orders.visit",
            status="in_progress",
        ),
        _card(
            "projects_active", "Running projects", "projects.project", status="active"
        ),
        _card("tasks_blocked", "Blocked tasks", "projects.task", status="blocked"),
        _latest(
            "visits_next", "Waiting to be planned", "work_orders.visit", status="draft"
        ),
    ),
    _page(
        "sales",
        "Sales",
        _card("leads_new", "New leads", "sales.lead", status="new"),
        _card(
            "leads_proposal", "Leads with a proposal", "sales.lead", status="proposal"
        ),
        _card(
            "leads_negotiation",
            "Leads in negotiation",
            "sales.lead",
            status="negotiation",
        ),
        _card("quotes_sent", "Quotes awaiting an answer", "sales.quote", status="sent"),
        _card(
            "orders_confirmed", "Confirmed orders", "sales.order", status="confirmed"
        ),
        _latest("leads_next", "Leads to take up", "sales.lead", status="new"),
    ),
)

router = APIRouter(tags=["web"])
for _one in PAGES:
    page_slot(router, _one)

NAVIGATION = tuple(nav_item(page, order=2 + at) for at, page in enumerate(PAGES))
WEB_PAGES = tuple(page.web_page for page in PAGES)
CATALOGUES = tuple(page.catalogue for page in PAGES)
WORDS = tuple(
    dict.fromkeys(
        text for page in PAGES for text in (page.title, *(p.label for p in page.parts))
    )
)
PERMISSIONS = tuple(
    PermissionSpec(
        code=page.read,
        description=f"Open the {page.title.default.lower()} starting page.",
        default_roles=("admin",),
    )
    for page in PAGES
)
