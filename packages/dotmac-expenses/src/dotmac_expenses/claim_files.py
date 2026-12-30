"""Claims another application approved, and their receipts, for the application
that pays.

``with_received_claims(module)``: this application pays; it receives the claims
and their files. The link to the integrator and to Files is here, so that the
side which only sends claims needs neither Files' part for outsiders nor this
file. Off until a person turns the flow on.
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
from dotmac_integration import connections, local
from dotmac_integration.app_feed_file import queue_files
from dotmac_integration.copying import restore_state
from dotmac_integration.flows import (
    FILE_TAKERS_POINT,
    FLOW_POINT,
    FileNotAccepted,
    FileNotHere,
    FileTaker,
    FlowSpec,
)
from dotmac_integration.mapping import RecordLink
from dotmac_integration.planes import installations
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_expenses import claim_received
from dotmac_expenses.claim_port import Receiver, install_receiver
from dotmac_expenses.claim_records import ClaimReceived

TAKER: Final = "expenses.claim_files"


def _reading(db: Any, tenant_id: UUID) -> set[str]:
    """The applications whose claims have been read here."""
    flow = claim_received.SOURCE
    found = set()
    for connection_id in local.connections_of(db, tenant_id, flow):
        installation = db.get(installations(tenant_id), connection_id)
        if installation is None:
            continue
        read = connections.lists_of(db, installation).get(flow)
        if read is None or read.last_success_at is None:
            continue
        revision = connections.current_revision(db, installation)
        config = {} if revision is None else revision.config_json or {}
        if name := config.get("source_application"):
            found.add(str(name))
    return found


def _project(db: Any, tenant_id: UUID, application: str, theirs: str) -> UUID | None:
    """Our project for theirs, where exactly one is matched."""
    found = set(
        db.scalars(
            select(RecordLink.own_id).where(
                RecordLink.tenant_id == tenant_id,
                RecordLink.installation_id.in_(
                    list(connections.reading_from(db, tenant_id, application))
                ),
                RecordLink.kind == "project",
                RecordLink.other_id == theirs,
                RecordLink.ended_at.is_(None),
            )
        )
    )
    return UUID(str(found.pop())) if len(found) == 1 else None


RECEIVER: Final = Receiver(restore_state, _project, _reading)
install_receiver(RECEIVER)


def _received(db: Any, tenant_id: UUID, file: Any, *, lock: bool = False) -> Any:
    query = select(ClaimReceived).where(
        ClaimReceived.tenant_id == tenant_id,
        ClaimReceived.installation_id == file.connection_id,
        ClaimReceived.other_id == file.record_id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def settled(db: Any, tenant_id: UUID, file: Any) -> bool:
    row = _received(db, tenant_id, file)
    return row is not None and file.file_id in row.files_taken


def keep(sessions: Any, tenant_id: UUID, file: Any, content: bytes) -> None:
    scope = TenantScope(tenant_id)
    try:
        with sessions.transaction() as db:
            row = _received(db, tenant_id, file, lock=True)
            if row is None:
                raise FileNotHere("its claim is not here")
            if file.file_id in row.files_taken:
                return
            file_id = receive(
                db,
                provider=upload_provider(db, scope=scope),
                scope=scope,
                kind=RECEIVED_FILES,
                record_type=claim_received.RECEIVED_TYPE,
                record_id=row.id,
                # one sender a record, so the hour's count is per claim
                sender_id=uuid5(file.connection_id, file.record_id),
                chunks=(content,),
                theirs=lambda lock: None,
                now=datetime.now(UTC),
                name="receipt",
            )
            row.files_taken = {**row.files_taken, file.file_id: str(file_id)}
            db.flush()
            claim_received.compare_row(db, row)  # it may come long after (D-1969)
    except (UnsafeFile, ConflictError) as refused:
        raise FileNotAccepted(
            f"A receipt was not accepted ({refused}): ask for it there"[:300]
        ) from None
    except (StorageError, StorageNotInstalled):
        raise FileNotHere("the file could not be stored") from None


def refused(db: Any, tenant_id: UUID, file: Any, words: str) -> None:
    row = _received(db, tenant_id, file, lock=True)
    if row is None:
        return
    row.file_note = words[:300]
    row.files_taken = {**row.files_taken, file.file_id: ""}
    db.flush()


FILE_TAKER: Final = FileTaker(TAKER, settled, keep, refused)


def _take(db: Any, record: Any) -> None:
    """The claim, then one task for each of its receipts, in the same save.
    Also for a claim handed in: a receipt may be sent only later."""
    row = claim_received.take(db, record)
    if row is None or row.standing not in (
        claim_received.ReceivedState.WAITING,
        claim_received.ReceivedState.HANDED_IN,
    ):
        return
    queue_files(
        db,
        tenant_id=record.tenant_id,
        taker=TAKER,
        connection_id=record.installation_id,
        resource=claim_received.SOURCE,
        record_id=str(record.payload["id"]),
        record=record.payload["record"],
    )


CLAIMS: Final = FlowSpec(
    code=claim_received.SOURCE,
    label=LocalizedText("expenses.flow.claims_to_pay", "Staff claims to pay"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource=claim_received.SOURCE,
    source_application="",
    apply=_take,
    record_kinds=(),
    one_connection=True,
)


def with_received_claims(base: Any) -> Any:
    """``base`` is the expenses module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_expenses.claim_files:claims_link",
                ("expenses", "integration", "files"),
            ),
        ),
    )


claims_link: Final = ModuleManifest(
    code="expenses_received_claims",
    version="0.1.0",
    joins=("expenses", "integration", "files"),
    effects=("none",),
    contributions=(
        Contribution(FLOW_POINT, CLAIMS),
        Contribution(FILE_TAKERS_POINT, FILE_TAKER),
    ),
)

__all__ = [
    "CLAIMS",
    "FILE_TAKER",
    "RECEIVER",
    "claims_link",
    "with_received_claims",
]
