"""The customer's signing pages in the portal, under their own sign-in.

The exact text is shown first and its fingerprint comes back with the
signature, so a changed text is refused. Signature and copy are saved together
or not at all. Which orders are the person's, what the published terms say and
where a copy is kept belong to other modules: the app says how, and until it
does there is no page.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.doctype_resource import waits_elsewhere
from dotmac_kernel.exceptions import ForbiddenError, NotFoundError
from dotmac_kernel.middleware.rate_limit import trusted_client_address
from dotmac_kernel.outside_switches import link_open
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import CUSTOMER, surface_path
from dotmac_kernel.wording import load_words
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from dotmac_commercial_agreements import contract_rules, signature
from dotmac_commercial_agreements.contract_link import SIGN
from dotmac_commercial_agreements.words import OWNER, words_in_force

__all__ = ["SignableOrder", "Terms", "install_signing", "router"]


@dataclass(frozen=True, slots=True)
class SignableOrder:
    order_ref: str
    customer_ref: str
    label: str


@dataclass(frozen=True, slots=True)
class Terms:
    terms_ref: str
    text: str


Orders = Callable[[Session, TenantScope, UUID], Sequence[SignableOrder]]
PublishedTerms = Callable[[Session, TenantScope], Terms | None]
KeepCopy = Callable[[Session, TenantScope, signature.Signed, UUID], None]
ReadCopy = Callable[[Session, TenantScope, UUID], bytes | None]
#: The customer accounts of the signed-in person.
Accounts = Callable[[Session, TenantScope, UUID], Sequence[UUID]]


@dataclass(frozen=True, slots=True)
class _Installed:
    orders: Orders
    terms: PublishedTerms
    keep_copy: KeepCopy
    read_copy: ReadCopy
    accounts: Accounts | None


_installed: _Installed | None = None


def install_signing(
    *,
    orders: Orders,
    terms: PublishedTerms,
    keep_copy: KeepCopy,
    read_copy: ReadCopy,
    accounts: Accounts | None = None,
) -> None:
    """``orders`` answers only with the signed-in person's own orders.
    ``keep_copy`` issues the document in the caller's transaction and raises if
    it can't."""
    global _installed
    _installed = _Installed(orders, terms, keep_copy, read_copy, accounts)
    waits_elsewhere(_to_sign)


def _to_sign(
    db: Session, tenant_id: UUID, person_id: UUID
) -> list[tuple[str, str, str]]:
    """What this person may sign now, for their portal's start page."""
    if _installed is None or not link_open(db, tenant_id, SIGN):
        return []
    scope = TenantScope(tenant_id)
    done = {
        s.order_ref
        for s in signature.own(db, scope=scope, signed_in_as=person_id)
        if s.withdrawn_at is None
    }
    return [
        (f"Sign: {order.label}", "agreement_to_sign", "order=" + quote(ref, safe=""))
        for ref, (order, terms) in _signable(db, scope, person_id).items()
        if terms is not None and ref not in done
    ]


def _ports() -> _Installed:
    if _installed is None:
        raise NotFoundError("There is no such page.")
    return _installed


def _signing_on(db: Session, tenant_id: UUID) -> None:
    """Signing in the portal follows the contract signing link's switch. What
    was signed stays readable."""
    if not link_open(db, tenant_id, SIGN):
        raise NotFoundError("Signing is not open.")


def _person(person: Any = Depends(require_web_party)) -> SignedInPerson:
    if not isinstance(person, SignedInPerson) or person.audience != CUSTOMER:
        raise ForbiddenError("This portal is not for you.")
    return person


def _words(request: Request, db: Session, tenant: Any) -> dict[str, str]:
    registry = getattr(request.app.state, "wording_registry", None)
    if registry is None:
        return words_in_force({})
    return words_in_force(load_words(db, registry, tenant.id, OWNER))


def _render(request: Request, name: str, context: dict, status: int = 200) -> Any:
    response = render(request, f"agreement_signing/{name}", context, status_code=status)
    response.headers["Cache-Control"] = "no-store"
    return response


def _signable(
    db: Session, scope: TenantScope, person_id: UUID
) -> dict[str, tuple[SignableOrder, Terms | None]]:
    """What this person may be asked to sign, each with its own text: their
    orders under the published terms, and their contracts' waiting versions."""
    ports = _ports()
    terms = ports.terms(db, scope)
    found = {
        order.order_ref: (order, terms) for order in ports.orders(db, scope, person_id)
    }
    if ports.accounts is not None:
        mine = ports.accounts(db, scope, person_id)
        for one in contract_rules.waiting(db, scope.tenant_id, mine):
            ref = str(one.version_id)
            found[ref] = (
                SignableOrder(ref, str(one.customer_id), one.label),
                Terms(one.terms_ref, one.text),
            )
    return found


def _order(
    db: Session, scope: TenantScope, person: SignedInPerson, order_ref: str
) -> tuple[SignableOrder, Terms | None]:
    """Another customer's order is answered as a missing one."""
    found = _signable(db, scope, person.id).get(order_ref)
    if found is None:
        raise NotFoundError("The record is not there.")
    return found


router = APIRouter(prefix="/agreements", tags=["web"])


@router.get("", name="agreements", response_model=None)
def agreements(
    request: Request,
    person: SignedInPerson = Depends(_person),
    db: Session = Depends(get_db),
    tenant: Any = Depends(require_tenant),
) -> HTMLResponse:
    scope = TenantScope(tenant.id)
    signed = signature.own(db, scope=scope, signed_in_as=person.id)
    done = {s.order_ref for s in signed if s.withdrawn_at is None}
    signable = _signable(db, scope, person.id)
    signing = link_open(db, tenant.id, SIGN)
    labels = {ref: order.label for ref, (order, _) in signable.items()}
    return _render(
        request,
        "list.html",
        {
            "words": _words(request, db, tenant),
            "open": [
                (
                    label,
                    surface_path(request, "agreement_to_sign")
                    + "?order="
                    + quote(ref, safe=""),
                )
                for ref, label in labels.items()
                if signing and signable[ref][1] is not None and ref not in done
            ],
            "signed": [
                (
                    s,
                    labels.get(s.order_ref, s.order_ref),
                    surface_path(request, "agreement_copy", agreement_id=s.id),
                )
                for s in signed
            ],
        },
    )


def _signing_page(
    request: Request,
    db: Session,
    tenant: Any,
    person: SignedInPerson,
    order_ref: str,
    error: str = "",
) -> Any:
    scope = TenantScope(tenant.id)
    _signing_on(db, tenant.id)
    order, terms = _order(db, scope, person, order_ref)
    if terms is None or not terms.text.strip():
        raise NotFoundError("There are no published terms.")
    return _render(
        request,
        "sign.html",
        {
            "words": _words(request, db, tenant),
            "order": order,
            "text": terms.text,
            "fingerprint": signature.fingerprint_of_text(terms.text),
            "sign_url": surface_path(request, "agreement_sign"),
            "error": error,
        },
        409 if error else 200,
    )


@router.get("/sign", name="agreement_to_sign", response_model=None)
def to_sign(
    order: str,
    request: Request,
    person: SignedInPerson = Depends(_person),
    db: Session = Depends(get_db),
    tenant: Any = Depends(require_tenant),
) -> HTMLResponse:
    return _signing_page(request, db, tenant, person, order)


async def _form(request: Request) -> dict[str, str]:
    return {k: str(v) for k, v in (await request.form()).items()}


@router.post("/sign", name="agreement_sign", response_model=None)
def sign(
    request: Request,
    form: dict[str, str] = Depends(_form),
    person: SignedInPerson = Depends(_person),
    db: Session = Depends(get_db),
    tenant: Any = Depends(require_tenant),
) -> Response:
    ports = _ports()
    scope = TenantScope(tenant.id)
    _signing_on(db, tenant.id)
    order, terms = _order(db, scope, person, form.get("order", ""))
    refused = _words(request, db, tenant)["refused"]
    if terms is None or form.get("agree") != "yes":
        return _signing_page(request, db, tenant, person, order.order_ref, refused)
    try:
        with db.begin_nested():
            made = signature.sign(
                db,
                scope=scope,
                signed_in_as=person.id,
                command=signature.Signing(
                    customer_ref=order.customer_ref,
                    order_ref=order.order_ref,
                    terms_ref=terms.terms_ref,
                    current_text=terms.text,
                    fingerprint_shown=form.get("fingerprint", ""),
                    signer_name=form.get("name", "")[:200],
                    signer_email=form.get("email", "")[:320],
                    internet_address=trusted_client_address(request)[:80],
                    browser=request.headers.get("user-agent", "")[:500] or None,
                ),
            )
            if contract_rules.is_version(db, tenant.id, order.order_ref):
                contract_rules.mark_signed(
                    db,
                    tenant.id,
                    UUID(order.order_ref),
                    made.signer_name,
                    made.signed_at,
                )
            ports.keep_copy(db, scope, made, person.id)
            write_audit_event(
                db,
                tenant_id=tenant.id,
                actor_party_id=person.id,
                actor_type="user",
                actor_id=str(person.id),
                action="commercial_agreement.signed",
                entity_type="signed_agreement",
                entity_id=str(made.id),
                details={"terms_ref": terms.terms_ref},
            )
    except (signature.SignatureRefused, contract_rules.NoLongerWaiting):
        return _signing_page(request, db, tenant, person, order.order_ref, refused)
    return RedirectResponse(surface_path(request, "agreements"), status_code=303)


@router.get("/copy/{agreement_id}", name="agreement_copy", response_model=None)
def copy(
    agreement_id: UUID,
    person: SignedInPerson = Depends(_person),
    db: Session = Depends(get_db),
    tenant: Any = Depends(require_tenant),
) -> Response:
    ports = _ports()
    scope = TenantScope(tenant.id)
    mine = signature.own(db, scope=scope, signed_in_as=person.id)
    if agreement_id not in {s.id for s in mine}:
        raise NotFoundError("The record is not there.")
    content = ports.read_copy(db, scope, agreement_id)
    if content is None:
        raise NotFoundError("The record is not there.")
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="agreement.pdf"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
