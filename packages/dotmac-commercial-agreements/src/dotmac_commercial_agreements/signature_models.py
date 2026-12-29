"""Tenant-plane signed agreements (only where the assembly selects that plane)."""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import ignored, says
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("agreements")
SEE: Final = "commercial_agreements.signature.read"
WITHDRAW: Final = "commercial_agreements.signature.withdraw"


def _tenant_id() -> Mapped[UUID]:
    return mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )


class SignatureStatus(enum.StrEnum):
    SIGNED = "signed"
    WITHDRAWN = "withdrawn"


class SignedAgreement(Base):
    """What a signed-in person agreed to. Never changed; only withdrawn."""

    __tablename__ = "signed_agreements"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_signed_agreements_tenant_id"),
        sa.Index(
            "uq_signed_agreements_order",
            "tenant_id",
            "order_ref",
            unique=True,
            postgresql_where=sa.text("withdrawn_at IS NULL"),
            sqlite_where=sa.text("withdrawn_at IS NULL"),
        ),
        sa.Index("ix_signed_agreements_signer", "tenant_id", "signed_in_as"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_id()
    customer_ref: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    #: The person of the portal login, never typed.
    signed_in_as: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    order_ref: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    terms_ref: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    text_shown: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    text_sha256: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    signer_name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    signer_email: Mapped[str] = mapped_column(sa.String(320), nullable=False)
    signed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(
        sa.String(16), nullable=False, default=SignatureStatus.SIGNED.value
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    withdrawn_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    withdraw_reason: Mapped[str | None] = mapped_column(sa.Text())


class SignedAgreementEvidence(Base):
    """Internet address and browser: here only, on no page, list or export."""

    __tablename__ = "signed_agreement_evidence"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["tenant_id", "agreement_id"],
            [f"{SCHEMA}.signed_agreements.tenant_id", f"{SCHEMA}.signed_agreements.id"],
            ondelete="CASCADE",
            name="fk_signed_agreement_evidence",
        ),
        {"schema": SCHEMA},
    )

    agreement_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = _tenant_id()
    internet_address: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    browser: Mapped[str | None] = mapped_column(sa.String(500))


TENANT_TABLES = (
    "signed_agreements",
    "signed_agreement_evidence",
    "customer_contracts",
    "contract_services",
    "contract_versions",
    "contract_wordings",
)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

# Read by `signature.evidence` under its own two rights; no page asks it yet.
table_words.say(
    SignedAgreementEvidence,
    written_by=("dotmac_commercial_agreements.signature:sign",),
    shown=False,
)


# what a merge and a retiring do with each column that may name a person
says(
    SignedAgreement.customer_ref,
    ignored("a signed paper keeps the name it was made in"),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        SignedAgreement,
        "withdrawn_by",
        reference("Withdrawn by", why="Who withdrew the signature."),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
