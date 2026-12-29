"""Where the files of a received invoice go: the files of outsiders, hung on the
offer, or on its bill where it has one by then. Each is taken once by the other
application's id.

``with_contractor_invoices(module)``: this application pays; it receives the
invoices and their files. The link to the integrator and to Files is here, so
that the side which only enters invoices needs neither Files nor this file.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_files.cleanup import StorageNotInstalled, upload_provider
from dotmac_files.contracts import UnsafeFile
from dotmac_files.outsiders import receive
from dotmac_files.own import RECEIVED_FILES
from dotmac_files.providers import StorageError
from dotmac_integration.app_feed_file import queue_files
from dotmac_integration.flows import (
    FILE_TAKERS_POINT,
    FLOW_POINT,
    FileNotAccepted,
    FileNotHere,
    FileTaker,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.command_guard import told
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.modules import LinkRef, ModuleManifest
from sqlalchemy import select

from dotmac_payables import invoice_offers
from dotmac_payables.invoice_feed import _flow
from dotmac_payables.invoice_offers import BILL_TYPE, OFFER_TYPE
from dotmac_payables.invoice_records import InvoiceOffer, OfferState

TAKER: Final = "payables.invoice_files"


def _offer(db: Any, tenant_id: UUID, file: Any, *, lock: bool = False) -> Any:
    query = select(InvoiceOffer).where(
        InvoiceOffer.tenant_id == tenant_id,
        InvoiceOffer.installation_id == file.connection_id,
        InvoiceOffer.other_id == file.record_id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def settled(db: Any, tenant_id: UUID, file: Any) -> bool:
    offer = _offer(db, tenant_id, file)
    return offer is not None and file.file_id in offer.files_taken


def keep(sessions: Any, tenant_id: UUID, file: Any, content: bytes) -> None:
    scope = TenantScope(tenant_id)
    try:
        with sessions.transaction() as db, told(db, "payables", "payables_services"):
            offer = _offer(db, tenant_id, file, lock=True)
            if offer is None:
                raise FileNotHere("its invoice is not here")
            if file.file_id in offer.files_taken:
                return
            on_bill = offer.standing == OfferState.ON_BILL and offer.bill_id
            file_id = receive(
                db,
                provider=upload_provider(db, scope=scope),
                scope=scope,
                kind=RECEIVED_FILES,
                record_type=BILL_TYPE if on_bill else OFFER_TYPE,
                record_id=offer.bill_id if on_bill else offer.id,
                # one sender a record, so the hour's count is per invoice
                sender_id=uuid5(file.connection_id, file.record_id),
                chunks=(content,),
                theirs=lambda lock: None,
                now=datetime.now(UTC),
                name="invoice",
            )
            offer.files_taken = {**offer.files_taken, file.file_id: str(file_id)}
    except (UnsafeFile, ConflictError) as refused:
        raise FileNotAccepted(
            f"A file was not accepted ({refused}): ask for it there"[:300]
        ) from None
    except (StorageError, StorageNotInstalled):
        raise FileNotHere("the file could not be stored") from None


def refused(db: Any, tenant_id: UUID, file: Any, words: str) -> None:
    with told(db, "payables", "payables_services"):
        offer = _offer(db, tenant_id, file, lock=True)
        if offer is None:
            return
        offer.file_note = words[:300]
        offer.files_taken = {**offer.files_taken, file.file_id: ""}
        db.flush()


FILE_TAKER: Final = FileTaker(TAKER, settled, keep, refused)


def _take(db: Any, record: Any) -> None:
    """The offer, then one task for each of its files, in the same save."""
    if invoice_offers.take(db, record) is None:
        return
    queue_files(
        db,
        tenant_id=record.tenant_id,
        taker=TAKER,
        connection_id=record.installation_id,
        resource=invoice_offers.SOURCE,
        record_id=str(record.payload["id"]),
        record=record.payload["record"],
    )


INVOICES: Final = _flow(invoice_offers.SOURCE, "Contractors' invoices to pay", _take)


def with_contractor_invoices(base: Any) -> Any:
    """``base`` is the payables module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_payables.invoice_files:invoices_link",
                ("payables", "integration", "files"),
            ),
        ),
    )


invoices_link: Final = ModuleManifest(
    code="payables_contractor_invoices",
    version="0.1.0",
    joins=("payables", "integration", "files"),
    effects=("none",),
    contributions=(
        Contribution(FLOW_POINT, INVOICES),
        Contribution(FILE_TAKERS_POINT, FILE_TAKER),
    ),
)
