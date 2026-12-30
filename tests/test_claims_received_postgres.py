"""Two at once, for claims another application sent: the same receipt attached
by a typed and a sent claim (D-1877), and the last vote against a receipt that
arrives late (D-1876). Not run. SQLite has neither lock. Made-up figures.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_expenses import (
    AttachStoredReceipt,
    attach_stored_receipt,
    claim_ground,
    claim_received,
    service,
)
from dotmac_expenses.claim_records import ClaimReceived
from dotmac_expenses.models import ExpenseClaim, ExpenseReceipt
from dotmac_expenses.service import attach_received_receipt
from dotmac_files import (
    FilePolicy,
    LocalDiskStorageProvider,
    get_file,
    prepare_upload,
    stage_file,
)
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select, text

from tests import test_expenses_approval_postgres as pg

pytestmark = pg.pytestmark
# the fixtures of the approval proofs: one migrated database, one company
admin, company = pg.admin, pg.company
_audit_actions, _one_approver = pg._audit_actions, pg._one_approver
NOW, Organisation = pg.NOW, pg.Organisation
_claim, _session, _shown = pg._claim, pg._session, pg._shown
_submit, _vote = pg._submit, pg._vote

JOB = "expenses.claims_received"


def _file(db: Any, tmp_path: Path, tenant: uuid.UUID, by: uuid.UUID) -> uuid.UUID:
    """The same content every time, a new stored file every time."""
    scope = TenantScope(tenant)
    prepared = prepare_upload(
        LocalDiskStorageProvider(tmp_path),
        scope=scope,
        policy=FilePolicy(
            max_bytes=1024,
            allowed_extensions=frozenset({".pdf"}),
            allowed_media_types=frozenset({"application/pdf"}),
        ),
        original_filename="receipt.pdf",
        declared_media_type="application/pdf",
        chunks=[b"%PDF-1.7\none receipt"],
        uploaded_by=by,
    )
    return stage_file(db, prepared=prepared).id


def _sent_row(
    db: Any, tenant: uuid.UUID, org: pg.Organisation, claim_id: uuid.UUID, **said: Any
) -> ClaimReceived:
    line = {
        "category": "their-fuel",
        "category_name": "Fuel",
        "words": "Diesel",
        "amount": "10.00",
        "tax": "0",
        "day": "2026-12-20",
        "files": ["f1"],
    }
    row = ClaimReceived(
        id=uuid.uuid4(),
        tenant_id=tenant,
        installation_id=uuid.uuid4(),
        application="sub",
        other_id=str(uuid.uuid4()),
        number="EXP-1",
        claimant="staff-ada",
        approver="staff-bola",
        claimant_party=org.claimant,
        approved_at=NOW,
        purpose="Fuel",
        claim_day=date(2026, 12, 22),
        currency_code="NGN",
        total=Decimal("10.00"),
        lines=[line],
        standing="handed_in",
        claim_id=claim_id,
        **said,
    )
    db.add(row)
    db.flush()
    return row


def _second_waits(
    admin: Any,
    tenant: uuid.UUID,
    first: Callable[[Any], None],
    second: Callable[[Any], None],
) -> list[BaseException]:
    """``second`` starts while ``first`` is not saved yet, and must wait."""
    failures: list[BaseException] = []

    def later() -> None:
        with _session(admin, tenant) as db:
            db.execute(text("SET LOCAL lock_timeout = '20s'"))
            try:
                second(db)
                db.commit()
            except BaseException as error:  # reported by the case
                failures.append(error)

    with _session(admin, tenant) as db:
        first(db)
        thread = threading.Thread(target=later)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), "the second did not wait for the first"
        db.commit()
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert all("lock timeout" not in str(x).lower() for x in failures), failures
    return failures


@pytest.mark.parametrize("typed_is_first", [True, False])
def test_one_receipt_at_the_same_moment_stands_once(
    admin, company, tmp_path: Path, typed_is_first: bool
) -> None:
    tenant, org = company
    scope = TenantScope(tenant)
    with _session(admin, tenant) as db:
        typed, sent = _claim(db, tenant, org), _claim(db, tenant, org)
        _sent_row(db, tenant, org, sent.id)
        typed_line, sent_line, sent_id = typed.lines[0].id, sent.lines[0].id, sent.id
        mine = _file(db, tmp_path, tenant, org.claimant)
        theirs = _file(db, tmp_path, tenant, org.claimant)
        db.commit()

    def by_typing(db: Any) -> None:
        attach_stored_receipt(
            db,
            scope=scope,
            command=AttachStoredReceipt(typed_line, mine),
            actor_party_id=org.claimant,
            actor_reference="person:ada",
            recorded_at=NOW,
        )

    def by_the_job(db: Any) -> None:
        claim = db.get(ExpenseClaim, sent_id)
        line = next(x for x in claim.lines if x.id == sent_line)
        with job_run(JOB), claim_ground.acting_for(sent_id):
            attach_received_receipt(
                db, scope=scope, line=line, file_id=theirs, recorded_at=NOW
            )

    order = (by_typing, by_the_job) if typed_is_first else (by_the_job, by_typing)
    failures = _second_waits(admin, tenant, *order)

    assert len(failures) == 1 and "already used" in str(failures[0]), failures
    with _session(admin, tenant) as db:
        assert len(db.scalars(select(ExpenseReceipt.id)).all()) == 1


@pytest.mark.parametrize("vote_is_first", [True, False])
def test_the_last_vote_against_a_late_receipt(
    admin, company, tmp_path: Path, monkeypatch, vote_is_first: bool
) -> None:
    """Either it is approved without the receipt and the receipt is only noted,
    or the vote is refused because what was shown has changed."""
    tenant, org = company
    road = SimpleNamespace(move=lambda *a: None, staff_take=None)
    monkeypatch.setattr(claim_received, "record_files_road", lambda: road)
    monkeypatch.setattr(
        claim_received, "stopped", stand_in(claim_received.stopped, lambda *a: False)
    )
    with _session(admin, tenant) as db:
        claim_id = _claim(db, tenant, org).id
        _submit(db, tenant, org, claim_id)
        file_id = _file(db, tmp_path, tenant, org.claimant)
        row_id = _sent_row(
            db,
            tenant,
            org,
            claim_id,
            files_named=["f1"],
            files_taken={"f1": str(file_id)},
        ).id
        shown = _shown(db, tenant, claim_id)
        db.commit()

    def vote(db: Any) -> None:
        _vote(db, tenant, org, claim_id, shown)

    def hand_in(db: Any) -> None:
        with job_run(JOB):
            claim_received.hand_in(db, tenant, row_id, NOW)

    order = (vote, hand_in) if vote_is_first else (hand_in, vote)
    failures = _second_waits(admin, tenant, *order)

    if vote_is_first:
        assert failures == []
        with _session(admin, tenant) as db:
            hand_in(db)
            assert db.get(ExpenseClaim, claim_id).status == "approved"
            assert db.get(ClaimReceived, row_id).note == claim_received.TOO_LATE
    else:
        assert len(failures) == 1, failures
        assert "deadlock" not in str(failures[0]).lower()
        with _session(admin, tenant) as db:
            assert db.get(ExpenseClaim, claim_id).status != "approved"


def test_one_receipt_kept_for_two_claims_at_once_is_compared(
    admin, company, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second waits for the first and then sees it (D-1969). Without the
    lock neither sees the other and both leave the comparison for good."""
    tenant, org = company

    def holding(db, *, tenant_id, record_type, checksum_sha256) -> set[uuid.UUID]:
        """What Files answers, from what this session can see."""
        return {
            row.id
            for row in db.scalars(select(ClaimReceived))
            for taken in row.files_taken.values()
            if taken
            and get_file(
                db, scope=TenantScope(tenant_id), file_id=uuid.UUID(taken)
            ).checksum_sha256
            == checksum_sha256
        }

    monkeypatch.setattr(service, "records_with_content", holding)
    monkeypatch.setattr(claim_received, "_SAME_TOLD", [])
    ids, files = [], []
    with _session(admin, tenant) as db:
        for _ in range(2):
            row = _sent_row(db, tenant, org, _claim(db, tenant, org).id)
            row.claim_id, row.standing = None, "paid_before"
            row.paid_before, row.paid_before_on = Decimal("10.00"), NOW.date()
            ids.append(row.id)
            files.append(_file(db, tmp_path, tenant, org.claimant))
        db.commit()

    def keeps(number: int) -> Callable[[Any], None]:
        def keep(db: Any) -> None:
            row = db.get(ClaimReceived, ids[number], with_for_update=True)
            row.files_taken = {"f1": str(files[number])}
            db.flush()
            claim_received.compare_row(db, row)
            db.flush()

        return keep

    assert _second_waits(admin, tenant, keeps(0), keeps(1)) == []
    with _session(admin, tenant) as db:
        assert db.get(ClaimReceived, ids[1]).same_receipt
