"""Suppliers from a file, the company included: the link of payables and imports.

The load made from the supplier's definition only writes the terms of a company
that is already there. This one, under the same code, wins over it: a company of
that name the person may see takes the terms; otherwise the company or person is
made as the "New supplier" page makes one, with its ways of being reached. A
person who is there already is never taken by their name. A likely double is
never made, and a name two companies share is for a person. No bank account and
no identity number comes from here.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_imports.contracts import (
    FieldSet,
    FieldSpec,
    ImportIssue,
    RowRejected,
    normalize_column,
)
from dotmac_imports.kinds import KINDS_POINT, ImportKind, ImportRecord, KindContext
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.models import Party, PartyType, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_own_fields import own_fields
from dotmac_party import (
    PartyInvariantError,
    PossibleDouble,
    Reach,
    find_doubles,
    normalised,
)
from sqlalchemy.orm import Session

from dotmac_payables import new_supplier
from dotmac_payables.records import SupplierTerms

_CHANGE: Final = "payables.supplier.change"
_OWN_NEEDED: Final = (
    "Your suppliers have a needed field of your own, which a file can't fill: "
    "add them one at a time"
)


def _given(record: ImportRecord, name: str) -> str:
    return str(record.first.get(name) or "").strip()


def _can(context: KindContext) -> Any:
    tenant = context.db.get(Tenant, context.tenant_id)
    party = context.db.get(Party, context.actor_id)

    def may(code: str) -> bool:
        if tenant is None or party is None:
            return False
        return authorize_party(context.db, tenant=tenant, party=party, code=code)

    return may


def _needs_own(context: KindContext) -> bool:
    """Whether the company has made a needed field of its own on Supplier. This
    load has no column for it, so it would make suppliers without it."""
    resource = next(
        (item for item in loaded_resources() if item.code == "payables.supplier"),
        None,
    )
    said: Any = SimpleNamespace(db=context.db, tenant_id=context.tenant_id)
    return any(one.required for one in own_fields(said, resource))


def _named(context: KindContext, name: str) -> list[UUID]:
    """Companies of this name among what the person may see."""
    found = find_doubles(
        context.db,
        scope=TenantScope(context.tenant_id),
        can=_can(context),
        kind=PartyType.organization,
        name=name,
    )
    return [party_id for party_id, _ in found]


def _made_as(record: ImportRecord) -> str:
    return _given(record, "made_as").casefold() or new_supplier.COMPANY


def _shown(record: ImportRecord) -> str:
    return f"{_given(record, 'name')} {_given(record, 'last_name')}".strip()


def _named_suppliers(context: KindContext, name: str) -> list[UUID]:
    """Persons of this name, seen, who are suppliers already."""
    found = find_doubles(
        context.db,
        scope=TenantScope(context.tenant_id),
        can=_can(context),
        kind=PartyType.person,
        name=name,
    )
    return [
        party_id
        for party_id, _ in found
        if _has_terms(context.db, context.tenant_id, party_id)
    ]


def _there(context: KindContext, record: ImportRecord) -> bool:
    """A person counts as there only where exactly one supplier has the name and,
    where the row gives a phone or e-mail, is reached on it. A name alone is not
    enough to skip a row that says another way to reach them (D-1610)."""
    found = _named_suppliers(context, _shown(record))
    if len(found) != 1:
        return False
    if not (reach := _reach(record)):
        return True
    reached = find_doubles(
        context.db,
        scope=TenantScope(context.tenant_id),
        can=_can(context),
        kind=PartyType.person,
        name="",
        reach=reach,
    )
    return found[0] in {party_id for party_id, _ in reached}


def _has_terms(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    return (
        db.scalar(
            sa.select(SupplierTerms.id).where(
                SupplierTerms.tenant_id == tenant_id,
                SupplierTerms.supplier == party_id,
            )
        )
        is not None
    )


def _reach(record: ImportRecord) -> tuple[Reach, ...]:
    return tuple(
        Reach(channel, value)
        for channel, value in (
            ("email", _given(record, "email")),
            ("phone", _given(record, "phone")),
        )
        if value
    )


def check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
    if _needs_own(context):
        return [ImportIssue("own_field_needed", _OWN_NEEDED)]
    currency = _given(record, "currency_code")
    # said at its row: the database takes three letters, and a longer word would
    # end the whole run
    if currency and not (
        len(currency) == 3 and currency.isascii() and currency.isalpha()
    ):
        return [
            ImportIssue("bad_currency", "A currency is three letters", "currency_code")
        ]
    for one in _reach(record):
        try:
            normalised(one.channel, one.value)
        except PartyInvariantError:
            return [
                ImportIssue(
                    "bad_contact", "This is not an e-mail or phone", one.channel
                )
            ]
    made_as = _made_as(record)
    if not new_supplier.names_fit(
        made_as, _given(record, "name"), _given(record, "last_name")
    ):
        return [
            ImportIssue(
                "bad_names",
                'Say "company" or "person"; a last name is for a person, and a '
                "first name has at most 100 letters",
                "made_as",
            )
        ]
    if made_as == new_supplier.PERSON:
        if _there(context, record):
            return []
    else:
        named = _named(context, _given(record, "name"))
        if len(named) > 1:
            return [ImportIssue("name_shared", "Two companies have this name", "name")]
        if named:
            return []
    if any(
        find_doubles(
            context.db,
            scope=TenantScope(context.tenant_id),
            can=_can(context),
            kind=kind,
            name=_shown(record),
            reach=_reach(record),
        )
        for kind in (PartyType.person, PartyType.organization)
    ):
        return [
            ImportIssue(
                "likely_double",
                "Somebody with this name, e-mail or phone is there already",
                "name",
            )
        ]
    return []


def exists(context: KindContext, record: ImportRecord) -> bool:
    if _made_as(record) == new_supplier.PERSON:
        return _there(context, record)
    named = _named(context, _given(record, "name"))
    return len(named) == 1 and _has_terms(context.db, context.tenant_id, named[0])


def write(context: KindContext, record: ImportRecord) -> dict[str, object]:
    may = _can(context)
    if not may(_CHANGE):
        raise RowRejected("not_allowed", "You can't change suppliers")
    if _needs_own(context):
        raise RowRejected("own_field_needed", _OWN_NEEDED)
    made_as = _made_as(record)
    named: list[UUID] = []
    if made_as == new_supplier.COMPANY and not _given(record, "last_name"):
        named = _named(context, _given(record, "name"))
    if len(named) > 1:
        raise RowRejected("name_shared", "Two companies have this name")
    made = not named
    if named:
        party_id = named[0]
    else:
        try:
            party_id = new_supplier.make_new(
                context.db,
                tenant_id=context.tenant_id,
                can=may,
                actor=context.actor_id,
                made_as=made_as,
                name=_given(record, "name"),
                last_name=_given(record, "last_name"),
                reach=_reach(record),
                registered_name=_given(record, "registered_name"),
            )
        except new_supplier.WrongNames:
            raise RowRejected("bad_names", "Check company or person") from None
        except PossibleDouble:
            raise RowRejected("likely_double", "Probably there already") from None
        except PartyInvariantError:
            raise RowRejected("bad_contact", "Check the name and contacts") from None
    terms = SupplierTerms(
        tenant_id=context.tenant_id,
        supplier=party_id,
        payment_days=int(_given(record, "payment_days")),
        currency_code=_given(record, "currency_code").upper() or None,
    )
    context.db.add(terms)
    context.db.flush()
    # whether the company is this load's or was there: only the first may ever
    # be taken back with the terms. Lists, so the rows of one save add up.
    return {
        "supplier": str(terms.id),
        "company": str(party_id),
        "made_company": [str(party_id)] if made else [],
    }


SUPPLIER_KIND: Final = ImportKind(
    # the code of the load made from the definition: this one stands in its place
    code="payables.supplier",
    name="Suppliers",
    makes=("supplier", "party"),
    permission="payables.supplier.import",
    also=(_CHANGE,),
    fields=FieldSet(
        (
            FieldSpec(
                "name",
                label="Name",
                aliases=frozenset({"supplier", "supplier name"}),
                required=True,
            ),
            FieldSpec("registered_name", label="Registered name"),
            FieldSpec("made_as", label="Company or person"),
            FieldSpec("last_name", label="Last name"),
            FieldSpec("email", label="E-mail", aliases=frozenset({"email"})),
            FieldSpec(
                "phone",
                label="Phone",
                keeps_text=True,
            ),
            FieldSpec(
                "payment_days",
                label="Days to pay",
                value_type="integer",
                least=0,
                most=3650,
                required=True,
            ),
            FieldSpec("currency_code", label="Usual currency"),
        )
    ),
    check=check,
    write=write,
    identity=lambda record: normalize_column(_shown(record)) or None,
    exists=exists,
    good_rows_permitted=True,
)


module = ModuleManifest(
    code="payables_imports",
    version="0.1.0",
    joins=("payables", "imports"),
    effects=("none",),
    contributions=(Contribution(KINDS_POINT, SUPPLIER_KIND),),
)

__all__ = ["SUPPLIER_KIND", "module"]
