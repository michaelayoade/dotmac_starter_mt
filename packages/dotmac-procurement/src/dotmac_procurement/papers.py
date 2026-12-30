"""A purchase order as a PDF, sent to the supplier. The same road as a quote.

``module`` here is purchasing with the templates and rendering modules: "Send
to supplier" on an approved order issues its PDF and sends it by the messages
road, in one save. The layout is the template ``procurement.purchase_order``
(channel email, its HTML part) where one is published; else a plain one. The app
says where files are kept: ``install_order_papers``.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_document_rendering import (
    ACCESS_POINT,
    IssuedAccess,
    IssuedFiles,
    IssueError,
    IssueRequest,
    MadePdf,
    issue_document,
    make_pdf,
    newest_documents,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import Party
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    RenderContext,
    messages_said,
    raise_notice,
    register_contexts,
    render_published_parts,
)
from sqlalchemy import select

from dotmac_procurement import notices, supplier_reminders
from dotmac_procurement.contracts import PurchaseOrderStatus
from dotmac_procurement.manifest import DECLARED, resources
from dotmac_procurement.models import (
    PurchaseOrder,
    PurchaseOrderLine,
    SupplierContract,
)

_TEMPLATE: Final = "procurement.purchase_order"
_KIND: Final = "procurement.purchase_order"
SEND_RIGHT: Final = "procurement.purchase_order.send"
_HEAD: Final = (
    "number",
    "supplier",
    "currency",
    "subtotal",
    "tax",
    "total",
    "ordered_on",
    "expected_on",
    "contract",
    "terms",
)
_LINE: Final = ("description", "quantity", "unit", "unit_price", "amount")
_SENDABLE: Final = (
    PurchaseOrderStatus.APPROVED,
    PurchaseOrderStatus.PARTIALLY_RECEIVED,
)
ORDER_SENT: Final = NoticeType(
    code="procurement.order_sent",
    label="Purchase order",
    variables=("number",),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    late_too=True,
    sample={"number": "PO-1"},
)
ORDER_SENT_TEXT: Final = MessageText(
    ORDER_SENT.code,
    "Purchase order {number}",
    "Our purchase order {number} is attached.",
)

register_contexts(
    RenderContext(
        _TEMPLATE,
        variables=_HEAD,
        lists={"lines": _LINE},
        description="A purchase order",
    )
)


def _word(name: str, text: str) -> LocalizedText:
    return LocalizedText(f"procurement.{name}", text)


_SEND: Final = _word("send_order", "Send to supplier")
_CONFIRM: Final = _word("send_order_confirm", "Send the order?")
_NOT_NOW: Final = _word("send_order_state", "Only an approved order is sent")
_NO_FILES: Final = _word("send_order_files", "Files are not set up for orders")
_NO_PERSON: Final = _word(
    "send_order_recipient",
    "The supplier has no e-mail address, or it was already sent today",
)
_NOT_MADE: Final = _word("send_order_not_made", "The PDF could not be made")

_installed: list[tuple[IssuedFiles, Callable[[str], MadePdf]]] = []


def install_order_papers(
    files: IssuedFiles, *, make: Callable[[str], MadePdf] = make_pdf
) -> None:
    _installed[:] = [(files, make)]


def _values(
    order: Any, lines: Any, supplier: str, contract: str = ""
) -> dict[str, Any]:
    return {
        "contract": contract,
        "number": order.order_number,
        "supplier": supplier,
        "currency": order.currency_code,
        "subtotal": str(order.subtotal),
        "tax": str(order.tax_amount),
        "total": str(order.total_amount),
        "ordered_on": str(order.ordered_on),
        "expected_on": str(order.expected_delivery_date or ""),
        "terms": order.terms or "",
        "lines": [
            {
                "description": line.description,
                "quantity": str(line.quantity_ordered),
                "unit": line.unit,
                "unit_price": str(line.unit_price),
                "amount": str(line.line_amount),
            }
            for line in lines
        ],
    }


def _plain(values: Mapping[str, Any]) -> str:
    def cells(row: Mapping[str, str], tag: str = "td") -> str:
        return "".join(f"<{tag}>{html.escape(row[n])}</{tag}>" for n in _LINE)

    titles = dict(
        zip(_LINE, ("Item", "Quantity", "Unit", "Price", "Amount"), strict=True)
    )
    totals = "".join(
        f"<p>{label}: {html.escape(values['currency'])} {html.escape(values[name])}</p>"
        for name, label in (
            ("subtotal", "Subtotal"),
            ("tax", "Tax"),
            ("total", "Total"),
        )
    )
    said = "".join(
        f"<p>{label}: {html.escape(values[name])}</p>"
        for name, label in (
            ("ordered_on", "Date"),
            ("expected_on", "Wanted by"),
            ("contract", "Contract"),
            ("terms", "Terms"),
        )
        if values[name]
    )
    return (
        "<!doctype html><meta charset='utf-8'>"
        f"<h1>Purchase order {html.escape(values['number'])}</h1>"
        f"<p>{html.escape(values['supplier'])}</p>{said}"
        f"<table><tr>{cells(titles, 'th')}</tr>"
        + "".join(f"<tr>{cells(row)}</tr>" for row in values["lines"])
        + f"</table>{totals}"
    )


def _layout(ctx: ListContext, values: Mapping[str, Any]) -> tuple[str, str]:
    """The page, and which layout drew it."""
    try:
        made = render_published_parts(ctx.db, ctx.tenant_id, _TEMPLATE, "email", values)
    except (NotFoundError, ConflictError):
        return _plain(values), "built-in"
    return (made.html, made.ref) if made.html else (_plain(values), "built-in")


def send_order(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    order = ctx.db.get(PurchaseOrder, record_id)
    if order is None or order.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_NOW)
    if order.status not in _SENDABLE:
        raise ActionRefused(_NOT_NOW)
    if not _installed:
        raise ActionRefused(_NO_FILES)
    files, make = _installed[0]
    supplier = (
        None
        if order.supplier_party_id is None
        else ctx.db.get(Party, order.supplier_party_id)
    )
    if supplier is None or supplier.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NO_PERSON)
    lines = ctx.db.scalars(
        select(PurchaseOrderLine)
        .where(
            PurchaseOrderLine.tenant_id == ctx.tenant_id,
            PurchaseOrderLine.order_id == order.id,
        )
        .order_by(PurchaseOrderLine.line_number)
    ).all()
    contract = (
        None
        if order.contract_id is None
        else ctx.db.get(SupplierContract, order.contract_id)
    )
    page, drawn = _layout(
        ctx,
        _values(
            order,
            lines,
            supplier.display_name,
            "" if contract is None else contract.number,
        ),
    )
    name = f"{order.order_number}.pdf"
    try:
        issued = issue_document(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            request=IssueRequest(
                # one document for one version of the order
                request_key=f"{_KIND}:{order.id}:{order.version}",
                record_type=_KIND,
                record_id=order.id,
                template_code=_TEMPLATE,
                template_version="1",
                layout_ref=drawn,
                issued_by=UUID(str(ctx.actor_id)),
                issued_at=ctx.now,
                filename=name,
            ),
            render=lambda _number: make(page),
            files=files,
        )
    except (IssueError, ValueError) as error:
        raise ActionRefused(_NOT_MADE) from error
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if not raise_notice(
        ctx.db,
        ctx.tenant_id,
        ORDER_SENT,
        key=f"{ORDER_SENT.code}:{issued.id}:{today}",
        values={"number": order.order_number},
        audiences={"recipient": (supplier.id,)},
        attachments=(
            AttachmentRef("issued_document", str(issued.id), name, "application/pdf"),
        ),
        about=(_KIND, order.id),
    ):
        raise ActionRefused(_NO_PERSON)


def delivery_column(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What became of the latest message of each order."""
    latest = newest_documents(db, scope=scope, record_type=_KIND, record_ids=list(ids))
    orders = {f"{ORDER_SENT.code}:{d}": q for q, d in latest.items()}
    said: dict[Any, str] = {}
    for key, status, reason in messages_said(db, scope.tenant_id, ORDER_SENT.code):
        order_id = orders.get(key.rsplit(":", 1)[0])
        if order_id is not None:
            said[order_id] = f"{status} ({reason})" if reason else status
    return said


def _keep_papers(files: Any) -> None:
    if not _installed:  # an application's own stays
        install_order_papers(files)


_WORDS: Final = (_SEND, _CONFIRM, _NOT_NOW, _NO_FILES, _NO_PERSON, _NOT_MADE)

module = module_manifest(
    *resources(
        order_actions=(
            action(
                "send_order",
                _SEND,
                SEND_RIGHT,
                send_order,
                confirm=_CONFIRM,
                refusals=(_NOT_NOW, _NO_FILES, _NO_PERSON, _NOT_MADE),
            ),
        ),
        order_computed=(computed("sent", "Sent", delivery_column),),
    ),
    **{
        **DECLARED,
        "dependencies": (
            *DECLARED["dependencies"],
            "document_rendering",
            "template_studio",
        ),
        "contributions": (
            *DECLARED.get("contributions", ()),
            Contribution(
                "document_rendering.files_wanted", Partner("procurement", _keep_papers)
            ),
            Contribution(NOTICE_POINT, ORDER_SENT),
            Contribution(MESSAGE_TEXTS_POINT, ORDER_SENT_TEXT),
            *(Contribution(NOTICE_POINT, one) for one in notices.TYPES),
            *(Contribution(MESSAGE_TEXTS_POINT, one) for one in notices.TEXTS),
            Contribution(
                ACCESS_POINT,
                IssuedAccess(
                    _KIND, "Purchase order", "procurement.purchase_order.read"
                ),
            ),
        ),
        "permissions": (
            *DECLARED.get("permissions", ()),
            PermissionSpec(
                code=SEND_RIGHT,
                description="Send a purchase order to its supplier.",
                default_roles=("admin",),
            ),
        ),
        "words": (*DECLARED["words"], *_WORDS),
    },
)

module = supplier_reminders.with_reminders(module)

__all__ = ["ORDER_SENT", "SEND_RIGHT", "install_order_papers", "module", "send_order"]
