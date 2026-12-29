"""A signed agreement: the exact text, one login, rights nobody holds by default."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from dotmac_commercial_agreements import signature

# declares the agreement's steps, as the composed application does
from dotmac_commercial_agreements.screens import module
from dotmac_commercial_agreements.signature_models import (
    SignedAgreement,
    SignedAgreementEvidence,
)
from dotmac_kernel.audit_record import _steps_by_action, acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Base, Tenant
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
SCOPE = TenantScope(TENANT)


@contextmanager
def _by_action(db: Session, code: str) -> Iterator[None]:
    """By the declared action: from and to are judged as the road judges them,
    inside a command that has opened no agreement status itself."""
    with _steps_by_action([SignedAgreementEvidence.__table__], ()):
        with acting(db, module, SignedAgreement, code):
            yield


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"public": None, "mod_agreements": None}
        },
    )
    Base.metadata.create_all(
        engine,
        tables=(
            Tenant.__table__,
            SignedAgreement.__table__,
            SignedAgreementEvidence.__table__,
        ),
    )
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="signing", name="Signing"))
        session.flush()
        yield session
    engine.dispose()


def _command(**changed: str) -> signature.Signing:
    values = {
        "customer_ref": "customer:1",
        "order_ref": "order:1",
        "terms_ref": "terms:v1",
        "current_text": "The terms.",
        "fingerprint_shown": signature.fingerprint_of_text("The terms."),
        "signer_name": "A Person",
        "signer_email": "person@example.com",
        "internet_address": "192.0.2.10",
    }
    return signature.Signing(**{**values, **changed})


def test_signing_keeps_the_text_shown_and_one_signature_per_order(
    db: Session,
) -> None:
    who = uuid.uuid4()
    made = signature.sign(db, scope=SCOPE, signed_in_as=who, command=_command())
    assert made.text_shown == "The terms."
    assert signature.own(db, scope=SCOPE, signed_in_as=who) == [made]
    assert signature.own(db, scope=SCOPE, signed_in_as=uuid.uuid4()) == []
    with pytest.raises(signature.SignatureRefused):
        signature.sign(db, scope=SCOPE, signed_in_as=who, command=_command())


@pytest.mark.parametrize(
    "who,changed",
    [
        (None, {}),
        (uuid.uuid4(), {"current_text": "Other terms."}),
        (uuid.uuid4(), {"current_text": ""}),
    ],
)
def test_no_login_a_changed_text_or_no_terms_means_no_signing(
    db: Session, who: uuid.UUID | None, changed: dict[str, str]
) -> None:
    with pytest.raises(signature.SignatureRefused):
        signature.sign(db, scope=SCOPE, signed_in_as=who, command=_command(**changed))


def test_staff_need_their_own_right_to_see_to_withdraw_and_for_evidence(
    db: Session,
) -> None:
    made = signature.sign(
        db, scope=SCOPE, signed_in_as=uuid.uuid4(), command=_command()
    )

    def nothing(code: str) -> bool:
        return False

    see_only = {signature.SEE}.__contains__
    for refused in (
        lambda: signature.read(db, scope=SCOPE, can=nothing, agreement_id=made.id),
        lambda: signature.evidence(db, scope=SCOPE, can=see_only, agreement_id=made.id),
        lambda: signature.withdraw(
            db,
            scope=SCOPE,
            can=see_only,
            actor=uuid.uuid4(),
            agreement_id=made.id,
            reason="r",
        ),
    ):
        with pytest.raises(signature.SignatureRefused):
            refused()
    assert not hasattr(made, "internet_address")


def test_withdrawing_keeps_the_text_and_changes_the_status(db: Session) -> None:
    made = signature.sign(
        db, scope=SCOPE, signed_in_as=uuid.uuid4(), command=_command()
    )
    with _by_action(db, "withdraw"):
        gone = signature.withdraw(
            db,
            scope=SCOPE,
            can=lambda code: True,
            actor=uuid.uuid4(),
            agreement_id=made.id,
            reason="signed by mistake",
        )
    row = db.get(SignedAgreement, made.id)
    assert row is not None and row.status == "withdrawn"
    assert gone.text_shown == made.text_shown
    assert gone.withdrawn_at is not None
