"""How customer state is named on screen: statuses, list capabilities, record kind."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from dotmac_ui.entities import EntityKindSpec
from dotmac_ui.lists import ListDefinition, ListFieldDefinition
from dotmac_ui.values import StatusView

from dotmac_customers.contracts import AccountStatus

__all__ = [
    "SEGMENT_LABELS",
    "segment_label",
    "CUSTOMER_KIND",
    "CUSTOMER_KIND_SPEC",
    "LIST_DEFINITION",
    "STATUS_LABELS",
    "status_options",
    "status_view",
]

CUSTOMER_KIND = "customer"

#: A suggestion for the host's entity table; the host may choose another path.
CUSTOMER_KIND_SPEC = EntityKindSpec(
    CUSTOMER_KIND, "/admin/customers/{id}", "customers.read", peekable=True
)

CATEGORY_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "residential": "Residential",
        "business": "Business",
        "government": "Government",
        "ngo": "NGO",
    }
)

_PRESENTATION: dict[AccountStatus, tuple[str, str]] = {
    AccountStatus.NEW: ("New", "info"),
    AccountStatus.ACTIVE: ("Active", "positive"),
    AccountStatus.SUSPENDED: ("Suspended", "warning"),
    AccountStatus.BLOCKED: ("Blocked", "warning"),
    AccountStatus.DISABLED: ("Disabled", "negative"),
    AccountStatus.CLOSED: ("Closed", "neutral"),
}

STATUS_LABELS: dict[str, str] = {
    status.value: label for status, (label, _tone) in _PRESENTATION.items()
}


def status_view(status: AccountStatus) -> StatusView:
    label, tone = _PRESENTATION[AccountStatus(status)]
    return StatusView(label, tone)


def status_options() -> tuple[tuple[str, str], ...]:
    return tuple((s.value, STATUS_LABELS[s.value]) for s in AccountStatus)


LIST_DEFINITION = ListDefinition(
    key="customers",
    noun="customer",
    noun_plural="customers",
    fields=(
        ListFieldDefinition("search", "Search", searchable=True),
        ListFieldDefinition("status", "Status", filterable=True),
        ListFieldDefinition("segment", "Segment", filterable=True),
        ListFieldDefinition("name", "Name", sortable=True),
        ListFieldDefinition("account_number", "Account number", sortable=True),
        ListFieldDefinition("created_at", "Created", sortable=True),
    ),
    default_sort="created_at",
    default_sort_dir="desc",
)


#: Labels for stored segment codes, declared once; a code not listed is shown as
#: stored (never re-cased). Tenant-editable labels replace this map in stage 1b.
SEGMENT_LABELS: Mapping[str, str] = MappingProxyType(
    {
        "BUSINESS": "Business",
        "ENTERPRISE": "Enterprise",
        "RESIDENTIAL": "Residential",
        "SME": "SME",
    }
)


def segment_label(segment: str | None) -> str | None:
    """The one label for a stored segment (list, record and Quick View alike)."""
    if not segment or not segment.strip():
        return None
    code = segment.strip()
    return SEGMENT_LABELS.get(code.upper(), code.replace("_", " "))
