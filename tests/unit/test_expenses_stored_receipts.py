"""Receipts that use files held by ``dotmac-files``."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from dotmac_approvals import module as approvals
from dotmac_expenses import (
    AttachReceipt,
    AttachStoredReceipt,
    ClaimLineDraft,
    Conflict,
    CreateCategory,
    CreateClaim,
    InvalidCommand,
    InvalidLifecycle,
    NotFound,
    NotPermitted,
    ReviseClaim,
    attach_receipt,
    attach_stored_receipt,
    create_category,
    create_claim,
    revise_claim,
)
from dotmac_expenses.claim_records import ClaimReceived
from dotmac_expenses.contracts import ClaimStatus
from dotmac_expenses.forms import own_receipt
from dotmac_expenses.manifest import module as expenses
from dotmac_expenses.models import TENANT_TABLES, ExpenseReceipt, metadata_table
from dotmac_expenses.service import add_line_receipt
from dotmac_files import (
    FileInUse,
    PreparedFile,
    attach_file,
    request_deletion,
    stage_file,
)
from dotmac_files.manifest import module as files
from dotmac_files.models import TenantFileHold, TenantFileLink, TenantStoredFile
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import OWN
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, PartyPerson, PartyType, Tenant
from dotmac_kernel.modules import MissingModuleDependencyError, ModuleRegistry
from dotmac_numbering import module as numbering
from dotmac_party.manifest import module as party
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

TENANT, OTHER = uuid.uuid4(), uuid.uuid4()
CLAIMANT = uuid.uuid4()
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
SCOPE = TenantScope(TENANT)
DIGEST = hashlib.sha256(b"receipt").hexdigest()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_expenses": None, "mod_files": None}
        },
    )
    for model in (
        Tenant,
        Party,
        PartyPerson,
        TenantStoredFile,
        TenantFileLink,
        TenantFileHold,
        ClaimReceived,  # read by every look at who may change a claim
    ):
        model.__table__.create(engine)
    for name in TENANT_TABLES:
        metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Tenant(id=TENANT, slug="alpha", name="Alpha"),
                Tenant(id=OTHER, slug="bravo", name="Bravo"),
                Party(
                    id=CLAIMANT,
                    tenant_id=TENANT,
                    party_type=PartyType.person,
                    display_name="Ada",
                ),
            ]
        )
        session.flush()
        session.add(PartyPerson(party_id=CLAIMANT, first_name="Ada", last_name="L"))
        session.flush()
        yield session
    engine.dispose()


def _file(
    db: Session, tenant: uuid.UUID = TENANT, uploader: uuid.UUID | None = CLAIMANT
) -> uuid.UUID:
    file_id = uuid.uuid4()
    return stage_file(
        db,
        prepared=PreparedFile(
            id=file_id,
            scope=TenantScope(tenant),
            provider_code="memory",
            storage_key=f"tenants/{tenant}/files/{file_id}",
            original_filename="receipt.pdf",
            size_bytes=7,
            declared_media_type="application/pdf",
            detected_media_type="application/pdf",
            checksum_sha256=f"sha256:{DIGEST}",
            uploaded_by=uploader,
        ),
    ).id


def _lines(category_id: uuid.UUID) -> list[ClaimLineDraft]:
    return [
        ClaimLineDraft(
            category_id=category_id,
            description="Diesel",
            claimed_amount=Decimal("10.00"),
            expense_date=date(2026, 12, 20),
        )
    ]


def _claim(db: Session):
    category = create_category(
        db,
        scope=SCOPE,
        command=CreateCategory(code=f"c{uuid.uuid4().hex[:6]}", name="Fuel"),
    )
    return create_claim(
        db,
        scope=SCOPE,
        command=CreateClaim(
            reference=f"CLM-{uuid.uuid4().hex[:8]}",
            claimant_party_id=CLAIMANT,
            purpose="Fuel",
            claim_date=date(2026, 12, 22),
            currency_code="NGN",
            lines=_lines(category.id),
        ),
        actor_reference="person:ada",
        recorded_at=NOW,
    )


def _attach(db: Session, line_id: uuid.UUID, file_id: uuid.UUID, **kwargs):
    return attach_stored_receipt(
        db,
        scope=SCOPE,
        command=AttachStoredReceipt(claim_line_id=line_id, file_id=file_id),
        actor_party_id=kwargs.get("party", CLAIMANT),
        actor_reference=kwargs.get("actor", "person:ada"),
        recorded_at=kwargs.get("at", NOW),
    )


def _count(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


def test_name_size_type_and_hash_come_from_files(db: Session) -> None:
    claim = _claim(db)
    file_id = _file(db)
    row = _attach(db, claim.lines[0].id, file_id)
    assert (row.original_filename, row.media_type, row.size_bytes, row.sha256) == (
        "receipt.pdf",
        "application/pdf",
        7,
        DIGEST,
    )
    assert [r.id for r in claim.lines[0].receipts] == [row.id]
    with pytest.raises(FileInUse):
        request_deletion(db, scope=SCOPE, file_id=file_id, now=NOW)


def test_refused_files_leave_neither_receipt_nor_link(db: Session) -> None:
    line = _claim(db).lines[0].id
    with pytest.raises(NotFound):
        _attach(db, line, uuid.uuid4())
    with pytest.raises(NotFound):
        _attach(db, line, _file(db, OTHER))
    pending = _file(db)
    request_deletion(db, scope=SCOPE, file_id=pending, now=NOW)
    with pytest.raises(InvalidLifecycle):
        _attach(db, line, pending)
    assert _count(db, ExpenseReceipt) == _count(db, TenantFileLink) == 0

    used = _file(db)
    _attach(db, line, used)
    with pytest.raises(Conflict):
        _attach(db, line, used)
    with pytest.raises(Conflict):
        _attach(db, _claim(db).lines[0].id, used)
    assert _count(db, ExpenseReceipt) == _count(db, TenantFileLink) == 1


def test_a_file_added_on_ones_own_page_is_the_lines_receipt(db: Session) -> None:
    """D-2468. The page links the file to the line, then tells the module."""
    line = _claim(db).lines[0]
    file_id = _file(db)
    attach_file(
        db,
        scope=SCOPE,
        file_id=file_id,
        record_type="expenses.claim_line",
        record_id=line.id,
        now=NOW,
        linked_by=CLAIMANT,
    )
    ctx = ListContext(
        db, TENANT, db.get(Party, CLAIMANT), str(CLAIMANT), NOW, audience=OWN
    )
    own_receipt(ctx, line.id, file_id, True)
    row = db.scalars(select(ExpenseReceipt)).one()
    assert (row.file_id, row.original_filename, row.media_type) == (
        file_id,
        "receipt.pdf",
        "application/pdf",
    )
    assert (row.size_bytes, row.sha256) == (7, DIGEST)
    # told twice: one receipt, one link
    with pytest.raises(ConflictError, match="already attached to this claim line"):
        own_receipt(ctx, line.id, file_id, True)
    assert _count(db, ExpenseReceipt) == _count(db, TenantFileLink) == 1
    # taken away again
    own_receipt(ctx, line.id, file_id, False)
    assert _count(db, ExpenseReceipt) == 0


def test_a_receipt_is_added_by_the_claimant_on_a_draft_only(db: Session) -> None:
    claim = _claim(db)
    line_id, file_id = claim.lines[0].id, _file(db)

    def add(who: uuid.UUID) -> None:
        add_line_receipt(
            db,
            scope=SCOPE,
            line_id=line_id,
            file_id=file_id,
            actor_party_id=who,
            recorded_at=NOW,
        )

    with pytest.raises(NotPermitted, match="only the claimant"):
        add(uuid.uuid4())
    claim.status = ClaimStatus.SUBMITTED
    db.flush()
    with pytest.raises(InvalidLifecycle, match="only be attached to a draft claim"):
        add(CLAIMANT)
    # nor does the refused file hang on the line
    assert _count(db, ExpenseReceipt) == _count(db, TenantFileLink) == 0


def _attach_old(db: Session, line_id: uuid.UUID, file_id: uuid.UUID, party):
    return attach_receipt(
        db,
        scope=SCOPE,
        command=AttachReceipt(
            claim_line_id=line_id,
            file_id=file_id,
            original_filename="receipt.pdf",
            media_type="application/pdf",
            size_bytes=7,
            sha256=DIGEST,
        ),
        actor_party_id=party,
        actor_reference="person:ada",
        recorded_at=NOW,
    )


@pytest.mark.parametrize("old", [False, True], ids=["stored", "attach_receipt"])
def test_the_claim_line_holds_the_receipt_of_a_command(db: Session, old: bool) -> None:
    """Planted: a receipt the claim page lists and nobody can open."""
    line, file_id = _claim(db).lines[0].id, _file(db)
    if old:
        _attach_old(db, line, file_id, CLAIMANT)
    else:
        _attach(db, line, file_id)
    link = db.scalars(select(TenantFileLink)).one()
    assert (link.record_type, link.record_id) == ("expenses.claim_line", line)
    with pytest.raises(Conflict, match="already attached to this claim line"):
        _attach(db, line, file_id)


@pytest.mark.parametrize("old", [False, True], ids=["stored", "attach_receipt"])
def test_only_the_claimant_attaches_only_their_own_upload(
    db: Session, old: bool
) -> None:
    line = _claim(db).lines[0].id
    someone = uuid.uuid4()

    def attach(file_id: uuid.UUID, party: uuid.UUID = CLAIMANT):
        if old:
            return _attach_old(db, line, file_id, party)
        return _attach(db, line, file_id, party=party)

    with pytest.raises(NotPermitted, match="no recorded uploader; upload it again"):
        attach(_file(db, uploader=None))
    with pytest.raises(NotPermitted, match="not uploaded by you"):
        attach(_file(db, uploader=someone))
    # Acting for the claimant: refused whoever uploaded the file.
    for uploader in (CLAIMANT, someone):
        with pytest.raises(NotPermitted, match="only the claimant"):
            attach(_file(db, uploader=uploader), party=someone)
    with pytest.raises(NotFound):
        attach(uuid.uuid4())
    assert _count(db, ExpenseReceipt) == _count(db, TenantFileLink) == 0
    attach(_file(db))
    assert _count(db, ExpenseReceipt) == 1


def test_bad_actor_or_time_writes_nothing(db: Session) -> None:
    line = _claim(db).lines[0].id
    file_id = _file(db)
    with pytest.raises(InvalidCommand):
        _attach(db, line, file_id, actor=" ")
    with pytest.raises(InvalidCommand):
        _attach(db, line, file_id, at=datetime(2026, 12, 22))
    assert _count(db, TenantFileLink) == 0


def test_revising_a_draft_releases_its_receipt_files(db: Session) -> None:
    claim = _claim(db)
    file_id = _file(db)
    _attach(db, claim.lines[0].id, file_id)
    revise_claim(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        command=ReviseClaim(
            purpose="Fuel again",
            claim_date=date(2026, 12, 22),
            lines=_lines(claim.lines[0].category_id),
        ),
    )
    request_deletion(db, scope=SCOPE, file_id=file_id, now=NOW)


def test_an_app_without_files_is_refused_at_composition() -> None:
    assert expenses.dependencies == ("files", "approvals", "numbering", "party")
    with pytest.raises(MissingModuleDependencyError):
        ModuleRegistry([expenses])
    registry = ModuleRegistry([expenses, files, approvals, numbering, party])
    with pytest.raises(MissingModuleDependencyError):
        registry.enabled_order(frozenset({"files"}))
