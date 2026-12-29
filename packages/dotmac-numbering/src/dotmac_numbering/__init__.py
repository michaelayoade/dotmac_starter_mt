"""Concurrency-safe allocation and formatting of configured document series.

The module allocates and formats. It does not decide what a number MEANS,
which documents require one, whether a series may have gaps, or when a fiscal
period begins — those belong to the owner issuing the document.

At-most-once execution is `dotmac_kernel.idempotency`'s, not this module's
(hard rule 23). The allocation receipt here is domain evidence: which number
was issued, for which period, against which business date.
"""

from dotmac_numbering.declared import DeclaredSeries, declare_series
from dotmac_numbering.documents import (
    PORTION,
    DocumentNumbers,
    UsedQuery,
)
from dotmac_numbering.findings import Finding, numbering_findings
from dotmac_numbering.formats import (
    FormatChange,
    change_format,
    format_changes,
    format_on,
    planned_format,
    withdraw_format,
)
from dotmac_numbering.manifest import module
from dotmac_numbering.migrations import versions_dir
from dotmac_numbering.models import (
    IMMUTABLE_TABLES,
    NO_PERIOD,
    PLATFORM_TABLES,
    RESET_POLICIES,
    SCHEMA,
    TENANT_TABLES,
    AllocationReceipt,
    NumberSeries,
    PlatformAllocationReceipt,
    PlatformNumberSeries,
    PlatformSeriesCounter,
    PlatformSeriesFormat,
    PlatformSeriesRepair,
    SeriesCounter,
    SeriesFormat,
    SeriesRepair,
)
from dotmac_numbering.replacement import (
    RESERVE_SCOPE,
    CollisionDomain,
    NumberCollision,
    NumberReservation,
    PeriodState,
    SeriesDefinition,
    create_series,
    enroll_series,
    read_period_state,
    read_series,
    reserve_number,
)
from dotmac_numbering.service import (
    ALLOCATE_SCOPE,
    MAX_DIGITS,
    MAX_SKIPS,
    MAX_VALUE,
    Allocation,
    HighestUsed,
    NumberingError,
    Repair,
    SeriesConfiguration,
    advance_to_at_least,
    allocate,
    configure_series,
    ensure_series,
    format_number,
    period_for,
    preview,
)

__version__ = "0.1.0a8"

__all__ = [
    "PORTION",
    "DeclaredSeries",
    "DocumentNumbers",
    "FormatChange",
    "PlatformSeriesFormat",
    "SeriesFormat",
    "change_format",
    "declare_series",
    "format_changes",
    "format_on",
    "planned_format",
    "withdraw_format",
    "Finding",
    "UsedQuery",
    "numbering_findings",
    "RESERVE_SCOPE",
    "CollisionDomain",
    "NumberCollision",
    "NumberReservation",
    "PeriodState",
    "SeriesDefinition",
    "create_series",
    "enroll_series",
    "read_period_state",
    "read_series",
    "reserve_number",
    "ALLOCATE_SCOPE",
    "IMMUTABLE_TABLES",
    "MAX_DIGITS",
    "MAX_SKIPS",
    "HighestUsed",
    "MAX_VALUE",
    "NO_PERIOD",
    "PLATFORM_TABLES",
    "RESET_POLICIES",
    "SCHEMA",
    "TENANT_TABLES",
    "Allocation",
    "AllocationReceipt",
    "NumberSeries",
    "NumberingError",
    "PlatformAllocationReceipt",
    "PlatformNumberSeries",
    "PlatformSeriesCounter",
    "PlatformSeriesRepair",
    "Repair",
    "SeriesConfiguration",
    "SeriesCounter",
    "SeriesRepair",
    "__version__",
    "advance_to_at_least",
    "allocate",
    "configure_series",
    "ensure_series",
    "format_number",
    "module",
    "period_for",
    "preview",
    "versions_dir",
]
