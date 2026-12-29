"""PostgreSQL proofs that a status of expenses moves by a press and only once
(D-396): for each road a press, a refusal and a second press.

Submit and cancel are a person's own; approval is a vote on the finished run's
ground, so the voter holds no right of expenses. Roads of advances that write
the books are not here: they need a ledger.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from dotmac_approvals import RunState
from dotmac_approvals import module as approvals
from dotmac_approvals.contracts import ContentChanged, NotEligible
from dotmac_expenses import cancel_claim
from dotmac_expenses.contracts import InvalidLifecycle
from dotmac_expenses.manifest import module as expenses
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.audit_record import set_audit_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.signed_in import STAFF, SignedInPerson
from sqlalchemy.orm import Session

from tests.process_catalogues import restored_process_catalogues
from tests.test_expenses_approval_postgres import (
    NOW,
    Organisation,
    _claim,
    _session,
    _shown,
    _submit,
    _vote,
    admin,
    company,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_MIGRATION_DATABASE_URL", "").startswith("postgresql"),
    reason="requires TEST_MIGRATION_DATABASE_URL (the owner) pointing at Postgres",
)

__all__ = ["admin", "company"]  # the fixtures, used by name


@pytest.fixture(scope="module", autouse=True)
def _audit_actions() -> Iterator[None]:
    import app.main  # noqa: F401 -- installs the composed rights first

    with restored_process_catalogues():
        install_audit_actions(AuditActionRegistry.from_manifests([approvals, expenses]))
        yield


def _sign(db: Session, tenant: uuid.UUID, person: uuid.UUID, *, rights: bool) -> None:
    set_audit_person(
        db,
        person_id=person,
        name="Made up",
        tenant_id=tenant,
        signed_in=SignedInPerson(
            id=person,
            tenant_id=tenant,
            display_name="Made up",
            email=None,
            audience=STAFF,
            permissions=frozenset(),
            all_permissions=rights,
        ),
    )


def _cancel(db: Session, tenant: uuid.UUID, claim_id: uuid.UUID) -> None:
    cancel_claim(
        db,
        scope=TenantScope(tenant),
        claim_id=claim_id,
        actor_reference="person:ada",
        cancelled_at=NOW,
    )


def test_submit_press_refused_twice(admin, company) -> None:
    tenant, org = company
    with _session(admin, tenant) as db:
        claim = _claim(db, tenant, org)
        _sign(db, tenant, org.claimant, rights=False)
        with pytest.raises(ForbiddenError):
            _submit(db, tenant, org, claim.id)
        _sign(db, tenant, org.claimant, rights=True)
        _submit(db, tenant, org, claim.id)
        assert claim.status == "submitted"
        with pytest.raises(InvalidLifecycle):
            _submit(db, tenant, org, claim.id)


def test_cancel_press_refused_twice(admin, company) -> None:
    tenant, org = company
    with _session(admin, tenant) as db:
        claim = _claim(db, tenant, org)
        _sign(db, tenant, org.claimant, rights=False)
        with pytest.raises(ForbiddenError):
            _cancel(db, tenant, claim.id)
        assert claim.status == "draft"
        _sign(db, tenant, org.claimant, rights=True)
        _cancel(db, tenant, claim.id)
        assert claim.status == "cancelled"
        _cancel(db, tenant, claim.id)  # the second press changes nothing
        assert claim.status == "cancelled"


def test_approve_by_vote_press_refused_twice(admin, company) -> None:
    tenant, org = company
    other = Organisation(org.claimant, uuid.uuid4())
    with _session(admin, tenant) as db:
        claim = _claim(db, tenant, org)
        _sign(db, tenant, org.claimant, rights=True)
        _submit(db, tenant, org, claim.id)
        shown = _shown(db, tenant, claim.id)
        _sign(db, tenant, other.manager, rights=False)
        # approvals' own refusal
        with pytest.raises(NotEligible):
            _vote(db, tenant, other, claim.id, shown)
        assert claim.status == "submitted"
        _sign(db, tenant, org.manager, rights=False)
        run = _vote(db, tenant, org, claim.id, shown)
        assert run.state is RunState.COMPLETED and run.acted_at is not None
        assert claim.status == "approved"
        with pytest.raises(ContentChanged):
            _vote(db, tenant, org, claim.id, shown)
        assert claim.status == "approved"
