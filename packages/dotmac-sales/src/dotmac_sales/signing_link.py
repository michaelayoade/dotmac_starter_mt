"""What the signing pages ask of other modules, where sales orders are what is
signed. Runs exactly when sales, commercial agreements, customers, document
rendering and template studio run.

The orders are the signed-in customer's own confirmed sales orders, the terms
are the published "agreement_terms" document template, and the signed copy is
an issued document that staff with the agreement right can open."""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from typing import Final
from uuid import UUID

from dotmac_commercial_agreements import signature
from dotmac_commercial_agreements.signature_models import (
    SignatureStatus,
    SignedAgreement,
)
from dotmac_commercial_agreements.web import (
    SignableOrder,
    Terms,
    install_signing,
)
from dotmac_customers import accounts_seen
from dotmac_document_rendering.models import IssuedDocument
from dotmac_document_rendering.pdf import make_pdf
from dotmac_document_rendering.register import (
    IssuedFiles,
    IssueRequest,
    issue_document,
    reprint_document,
)
from dotmac_document_rendering.screens import ACCESS_POINT, IssuedAccess, letter_html
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.module_choice import switched_off
from dotmac_kernel.modules import ModuleManifest
from dotmac_template_studio import service as templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales import definitions as sales
from dotmac_sales.models import SalesOrder

RECORD: Final = "commercial_agreements.signed_agreement"
_SLUG: Final = "agreement_terms"
_CHANNEL: Final = "document"
#: Filled once the signing pages are told where the signed copy is kept.
_INSTALLED: Final[list[bool]] = []


def _accounts(db: Session, scope: TenantScope, person_id: UUID) -> list[UUID]:
    seen = accounts_seen(scope.tenant_id).subquery()
    return list(db.scalars(select(seen.c.id).where(seen.c.party_id == person_id)))


def _orders(db: Session, scope: TenantScope, person_id: UUID) -> list[SignableOrder]:
    refs = _accounts(db, scope, person_id)
    if not refs:
        return []
    found = db.scalars(
        select(SalesOrder)
        .where(
            SalesOrder.tenant_id == scope.tenant_id,
            SalesOrder.customer_ref.in_(refs),
            SalesOrder.status == "confirmed",
        )
        .order_by(SalesOrder.created_at, SalesOrder.id)
    )
    day = partial(company_day, db, scope.tenant_id)
    return [
        SignableOrder(
            str(order.id),
            str(order.customer_ref),
            f"{order.number} {day(order.created_at):%Y-%m-%d}",
        )
        for order in found
    ]


def _terms(db: Session, scope: TenantScope) -> Terms | None:
    """None until somebody publishes the terms: then nothing can be signed."""
    try:
        template = templates.get_by_slug(db, scope.tenant_id, _SLUG, _CHANNEL)
    except NotFoundError:
        return None
    revision = templates.get_published(db, scope.tenant_id, template.id)
    if revision is None or not template.is_active:
        return None
    _, text = templates.render_published(
        db, scope.tenant_id, _SLUG, _CHANNEL, {}, strict=False
    )
    return Terms(f"{_SLUG}:{revision.version}", text) if text.strip() else None


def _signable(db: Session, tenant_id: UUID) -> bool:
    """Nobody is asked to sign where the page isn't there (no place for the copy,
    or commercial agreements switched off) or while no terms are published."""
    if not _INSTALLED or switched_off(SignedAgreement.__table__.schema):
        return False
    return _terms(db, TenantScope(tenant_id)) is not None


def _issued(db: Session, scope: TenantScope, agreement_id: UUID) -> UUID | None:
    return db.scalar(
        select(IssuedDocument.id).where(
            IssuedDocument.tenant_id == scope.tenant_id,
            IssuedDocument.record_type == RECORD,
            IssuedDocument.record_id == agreement_id,
        )
    )


def _signed(
    db: Session, tenant_id: UUID, order_ids: list[UUID]
) -> dict[UUID, datetime]:
    """When each of these orders was signed; a withdrawn one is not."""
    wanted = {str(order_id): order_id for order_id in order_ids}
    found = db.execute(
        select(SignedAgreement.order_ref, SignedAgreement.signed_at).where(
            SignedAgreement.tenant_id == tenant_id,
            SignedAgreement.order_ref.in_(wanted),
            SignedAgreement.status == SignatureStatus.SIGNED,
        )
    )
    return {wanted[ref]: at for ref, at in found}


def _install(files: IssuedFiles) -> None:
    def keep(
        db: Session, scope: TenantScope, signed: signature.Signed, person_id: UUID
    ) -> None:
        text = (
            f"{signed.text_shown}\n\n{signed.signer_name}\n{signed.signer_email}"
            f"\n{signed.signed_at:%Y-%m-%d %H:%M %Z}"
        )
        issue_document(
            db,
            scope=scope,
            request=IssueRequest(
                request_key=f"signed-agreement:{signed.id}",
                record_type=RECORD,
                record_id=signed.id,
                template_code=_SLUG,
                template_version=signed.terms_ref[:64],
                issued_by=person_id,
                issued_at=datetime.now(UTC),
                filename=f"agreement-{signed.id}.pdf",
            ),
            render=lambda number: make_pdf(letter_html("Signed agreement", text)),
            files=files,
        )

    def read(db: Session, scope: TenantScope, agreement_id: UUID) -> bytes | None:
        found = _issued(db, scope, agreement_id)
        if found is None:
            return None
        return reprint_document(db, scope=scope, document_id=found, files=files)

    install_signing(
        orders=_orders,
        terms=_terms,
        keep_copy=keep,
        read_copy=read,
        accounts=_accounts,
    )
    _INSTALLED[:] = [True]


sales.SIGNED[:] = [_signed]
sales.SIGNABLE[:] = [_signable]

module = ModuleManifest(
    code="sales_signing",
    version="0.1.0",
    joins=(
        "sales",
        "commercial_agreements",
        "customers",
        "document_rendering",
        "template_studio",
    ),
    effects=("none",),
    contributions=(
        # who may open the copy of a signed agreement: whoever may see it
        Contribution(
            ACCESS_POINT, IssuedAccess(RECORD, "Signed agreement", signature.SEE)
        ),
        # told where issued documents are kept: without it nothing can be signed
        Contribution(
            "document_rendering.files_wanted", Partner("sales_signing", _install)
        ),
    ),
)

__all__ = ["RECORD", "module"]
