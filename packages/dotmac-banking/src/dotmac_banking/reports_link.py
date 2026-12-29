"""Banking with reporting: a payment file is made from a page-made layout of a
bank file's lines.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import GivenFile
from dotmac_kernel.report_declarations import LAYOUT_EXAMPLES_POINT, LayoutExample
from dotmac_kernel.suggestions import Suggestion
from dotmac_reporting import exports, layouts
from dotmac_reporting.access import viewer_of
from dotmac_reporting.errors import ReportingNotFound, ReportingRefused

from dotmac_banking.outside import FILE_MAKER


def _viewer(ctx: ListContext) -> tuple[Tenant, Party, Any]:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    party = ctx.db.get(Party, UUID(str(ctx.actor_id)))
    assert tenant is not None and party is not None
    return tenant, party, viewer_of(ctx.db, tenant, party)


def layout_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The layouts this person may use that are of a bank file's lines."""
    from dotmac_banking.filelines import BANK_FILE_LINES

    _, _, viewer = _viewer(ctx)
    offered = layouts.offered(ctx.db, scope=TenantScope(ctx.tenant_id), viewer=viewer)
    return [
        Suggestion(f"{view.code}:{view.version}", view.name)
        for view in offered
        if any(
            data.code == BANK_FILE_LINES.code
            for data in layouts.sources_of(view.data, viewer)
        )
    ]


def take_file(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> GivenFile:
    """The file of every waiting line, built in the action's own save."""
    from dotmac_banking.bankfile import take_bank_file

    tenant, party, viewer = _viewer(ctx)
    code, _, version = str(values.get("layout") or "").rpartition(":")
    try:
        made = take_bank_file(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            viewer=viewer,
            file_id=UUID(str(record_id)),
            code=code,
            version=int(version or "0"),
            reason=str(values.get("why_again") or ""),
            now=datetime.now(UTC),
            snapshot=lambda: exports.snapshot(ctx.tenant_id),
            may=lambda right: authorize_party(
                ctx.db, tenant=tenant, party=party, code=right
            ),
        )
    except (ExportRefused, ReportingNotFound, ReportingRefused) as refused:
        raise ConflictError(str(refused), code="blocked") from refused
    if made.warnings and not values.get("accept_warnings"):
        raise ConflictError(
            "; ".join(made.warnings) + ". Accept the warnings to take it so.",
            code="blocked",
        )
    result = made.result
    return GivenFile(
        result.filename,
        result.headers.get("Content-Type", "application/octet-stream"),
        result.body,
    )


class _Maker:
    def choices(self, ctx: ListContext, record_id: UUID) -> list[Suggestion]:
        return layout_choices(ctx, record_id)

    def take(
        self, ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
    ) -> GivenFile:
        return take_file(ctx, record_id, values)

    def make(self, db: Any, **asked: Any) -> Any:
        return layouts.make_file(db, **asked)


#: A start for a bank's own file of payments, salaries among them: copied on the
#: layouts page and changed to the columns the bank asks for. Nobody uses it
#: until the copy is published.
EXAMPLE = LayoutExample(
    "banking.transfer_file",
    "Bank transfer file",
    "bank_payments",
    tuple(
        {"heading": heading, "sources": [{"field": field}]}
        for field, heading in (
            ("account_number", "Account number"),
            ("bank_code", "Bank code"),
            ("payee_name", "Account name"),
            ("amount", "Amount"),
            ("reference", "Narration"),
        )
    ),
)

module = ModuleManifest(
    code="banking_reporting",
    version="0.1.0a1",
    core=False,
    joins=("banking", "reporting"),
    job_package="dotmac_banking",
    effects=("none",),
    contributions=(
        Contribution(FILE_MAKER, Partner("banking_reporting", _Maker())),
        Contribution(LAYOUT_EXAMPLES_POINT, EXAMPLE),
    ),
)

__all__ = ["layout_choices", "module", "take_file"]
