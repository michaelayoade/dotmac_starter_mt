"""Refused sign-ins (D-1529): a dialled name that is no login here is not stored,
and the list answers it for no row, old ones included. Written new, not run."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_network_access.contracts import (
    UNKNOWN_LOGIN,
    AuthenticationOutcome,
    RecordAuthentication,
)
from dotmac_network_access.logins import create_login
from dotmac_network_access.models import (
    ALL_MODELS,
    SCHEMA,
    AuthenticationObservation,
)
from dotmac_network_access.pages import REFUSED_SIGN_IN, _dialled
from dotmac_network_access.service import record_authentication
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_network_suite_services import NOW, _module_db, _tenant

_LOGIN = "walk@made-up"
_TYPED = "made-up typed text"


def _told(
    db: Session,
    tenant_id: UUID,
    name: str,
    number: int,
    outcome: AuthenticationOutcome = AuthenticationOutcome.REJECTED,
) -> str:
    return record_authentication(
        db,
        tenant_id=tenant_id,
        command=RecordAuthentication(
            subject_ref=name,
            nas_ref="192.0.2.1",
            session_ref=None,
            outcome=outcome,
            reason_code="access_reject",
            source_ref=f"radpostauth:{number}",
            observed_at=NOW + timedelta(seconds=number),
            fingerprint=f"digest-of-{name}-{number}",
        ),
    ).subject_ref


def _login(db: Session, tenant_id: UUID, name: str) -> None:
    create_login(
        db,
        tenant_id=tenant_id,
        login_id=uuid4(),
        service_ref=f"service:{name}",
        username=name,
    )


def test_a_name_that_is_no_login_here_is_not_stored() -> None:
    with _module_db(SCHEMA, ALL_MODELS) as db:
        tenant_id, other = _tenant(db), _tenant(db)
        _login(db, tenant_id, _LOGIN)
        _login(db, other, _TYPED)  # another company's login makes it no name here

        assert _told(db, tenant_id, _LOGIN, 1) == _LOGIN
        for number, name in enumerate((_TYPED, f"{_LOGIN} ", _LOGIN.upper()), start=2):
            assert _told(db, tenant_id, name, number) == UNKNOWN_LOGIN, name
        # told twice, one row
        _told(db, tenant_id, _TYPED, 2)
        rows = db.scalars(
            select(AuthenticationObservation).where(
                AuthenticationObservation.tenant_id == tenant_id
            )
        ).all()
        assert len(rows) == 4
        kept = [f"{row.subject_ref} {row.fingerprint}" for row in rows]
        assert not [words for words in kept if _TYPED in words]
        # an accepted attempt is as it was
        accepted = _told(db, tenant_id, _TYPED, 9, AuthenticationOutcome.ACCEPTED)
        assert accepted == _TYPED


def test_a_row_from_before_answers_the_fixed_word() -> None:
    with _module_db(SCHEMA, ALL_MODELS) as db:
        tenant_id = _tenant(db)
        _login(db, tenant_id, _LOGIN)
        rows = [
            AuthenticationObservation(
                tenant_id=tenant_id,
                subject_ref=name,
                nas_ref="192.0.2.1",
                outcome="rejected",
                source_ref=f"old:{number}",
                observed_at=NOW,
                fingerprint=f"old:{number}",
            )
            for number, name in enumerate((_TYPED, _LOGIN))
        ]
        db.add_all(rows)
        db.flush()
        said = _dialled(
            db,
            TenantScope(tenant_id),
            [row.id for row in rows],
            None,  # type: ignore[arg-type]
        )
        assert [said[row.id] for row in rows] == [UNKNOWN_LOGIN, _LOGIN]


def test_the_list_reads_the_stored_name_on_no_road() -> None:
    declared = {column.name for column in REFUSED_SIGN_IN.data.columns}
    assert declared == {"id", "observed_at", "nas_ref", "login"}
