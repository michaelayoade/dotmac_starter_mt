"""Behavior of configurable banking masters. Money is in
tests/test_banking_commands_postgres.py."""

from __future__ import annotations

from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from dotmac_banking import (
    BankAccountInput,
    BankInstitutionInput,
    create_bank_account,
    create_bank_institution,
    update_bank_account,
    update_bank_institution,
)
from dotmac_banking.models import TENANT_MODELS
from dotmac_kernel import settings_crypto
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Currency
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NGN = Currency("NGN", 2)


@pytest.fixture
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_banking": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, *(model.__table__ for model in TENANT_MODELS)],
    )
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _tenant(db: Session) -> Tenant:
    tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(tenant)
    db.flush()
    return tenant


def _account(db: Session, tenant_id):
    institution = create_bank_institution(
        db,
        tenant_id=tenant_id,
        command=BankInstitutionInput(
            code="bank-a",
            name="Configurable Bank",
            country_code="NG",
            clearing_code="001",
        ),
    )
    account = create_bank_account(
        db,
        tenant_id=tenant_id,
        command=BankAccountInput(
            institution_id=institution.id,
            account_code="OPERATING",
            account_name="Operating cash",
            account_identifier="0000000001",
            account_type_code="current",
            currency=NGN,
            cash_account_ref="ledger-account:cash-main",
        ),
    )
    return institution, account


def test_bank_institution_and_account_are_tenant_managed_crud(db: Session) -> None:
    tenant = _tenant(db)
    institution, account = _account(db, tenant.id)

    update_bank_institution(
        db,
        tenant_id=tenant.id,
        institution_id=institution.id,
        name="Renamed Bank",
        clearing_code="002",
    )
    update_bank_account(
        db,
        tenant_id=tenant.id,
        account_id=account.id,
        account_name="Primary operating cash",
        cash_account_ref="ledger-account:cash-primary",
    )

    assert institution.name == "Renamed Bank"
    assert institution.clearing_code == "002"
    assert account.account_name == "Primary operating cash"
    assert account.cash_account_ref == "ledger-account:cash-primary"


@pytest.fixture(autouse=True)
def app_key(monkeypatch) -> None:
    """The account number is sealed, so saving one needs a key."""
    monkeypatch.setenv(settings_crypto.KEY_ENV_VAR, Fernet.generate_key().decode())
