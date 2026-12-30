"""What a person does with a supplier another application sent."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import Entry
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_party import (
    NewCompany,
    PartyInvariantError,
    PossibleDouble,
    Reach,
    make_company,
)
from sqlalchemy import select

from dotmac_payables import supplier_party, supplier_port
from dotmac_payables.records import (
    ContractorReceived,
    OfferStanding,
    SupplierOffer,
    SupplierTerms,
)

#: The integrator's list of one supplier here and there.
KIND: Final = "supplier"


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"payables.offer.{name}", said)


_GONE = _words("gone", "Already dealt with")
_DOUBLE = _words(
    "double",
    "This may already exist: choose It is this supplier. If they are a customer "
    "only, make them a supplier first",
)
_LIKELY = (
    "A supplier like this already exists: {names}. Choose It is this supplier, "
    "or tick This is another company"
)
_REACH = _words("reach", "The e-mail or phone sent is not a usable one")
_REASON = _words("reason", "Say why the match is wrong")
_LONG = _words("long", "Say why in 240 characters at most")
_NO_CONNECTION = _words("no_connection", "That connection can't be corrected now")
_NOT_UNDONE = _words("not_undone", "You can't correct matches between systems")
_TAKEN = _words("taken", "That supplier is already another one there")
_MATCHED_OTHERWISE = _words(
    "matched_otherwise",
    "This contractor is matched to another supplier on an earlier connection: "
    "undo that match first, with the reason",
)
_NO_EARLIER = _words("no_earlier", "No one earlier match to take over")
_RIGHT: Final = "payables.supplier_offer.change"
#: Taking an offer changes the suppliers too.
_SUPPLIERS: Final = "payables.supplier.change"
_NOT_YOURS = _words("not_yours", "You can't change suppliers")


def _offer(ctx: ListContext, record_id: Any, standing: OfferStanding) -> Any:
    offer = ctx.db.get(SupplierOffer, record_id, with_for_update=True)
    if offer is None or offer.tenant_id != ctx.tenant_id or offer.standing != standing:
        raise ActionRefused(_GONE)
    return offer


def _may_take(ctx: ListContext) -> None:
    if not ctx.can(_SUPPLIERS):
        raise ActionRefused(_NOT_YOURS)


def _link(ctx: ListContext, offer: SupplierOffer, terms: Any) -> None:
    integrator = supplier_port.integrator()
    if integrator is None:
        raise ActionRefused(_NO_CONNECTION)
    from dotmac_payables import contractor_work

    if why := contractor_work.suppliers_one_way(
        ctx.db, ctx.tenant_id, offer.installation_id
    ):
        raise SaidRefusal(why)
    _not_moved(ctx, offer, terms)
    if not integrator.link(ctx, offer.installation_id, str(terms.id), offer.other_id):
        raise ActionRefused(_TAKEN)
    offer.supplier = terms.supplier
    offer.standing = OfferStanding.ACCEPTED


def _siblings(ctx: ListContext, offer: Any) -> list[Any]:
    """The same contractor matched on another connection of the same
    application (a replaced one)."""
    integrator = supplier_port.integrator()
    if integrator is None:
        raise ActionRefused(_NO_CONNECTION)
    application = integrator.source_of(ctx.db, ctx.tenant_id, offer.installation_id)
    if not application:
        return []
    theirs = integrator.reading_from(ctx.db, ctx.tenant_id, application)
    return list(
        ctx.db.scalars(
            select(SupplierOffer).where(
                SupplierOffer.tenant_id == ctx.tenant_id,
                SupplierOffer.installation_id.in_(theirs),
                SupplierOffer.installation_id != offer.installation_id,
                SupplierOffer.other_id == offer.other_id,
                SupplierOffer.supplier.is_not(None),
            )
        )
    )


def _not_moved(ctx: ListContext, offer: Any, terms: Any) -> None:
    """A contractor whose visits were received goes to another supplier only
    after the earlier match is undone, with its reason."""
    received_from = ctx.db.scalar(
        select(ContractorReceived.id)
        .where(
            ContractorReceived.tenant_id == ctx.tenant_id,
            ContractorReceived.contractor == offer.other_id,
        )
        .limit(1)
    )
    if received_from is None:
        return
    if any(other.supplier != terms.supplier for other in _siblings(ctx, offer)):
        raise ActionRefused(_MATCHED_OTHERWISE)


def take_as_before(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    """ "Match as before": a replaced connection carries its matches over."""
    _may_take(ctx)
    offer = _offer(ctx, record_id, OfferStanding.WAITING)
    held = {other.supplier for other in _siblings(ctx, offer)}
    if len(held) != 1:
        raise ActionRefused(_NO_EARLIER)
    terms = ctx.db.scalar(
        select(SupplierTerms).where(
            SupplierTerms.tenant_id == ctx.tenant_id,
            SupplierTerms.supplier == held.pop(),
        )
    )
    if terms is None:
        raise ActionRefused(_NO_EARLIER)
    _link(ctx, offer, terms)


def take_new(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    _may_take(ctx)
    offer = _offer(ctx, record_id, OfferStanding.WAITING)
    another = bool(values.get("another"))
    if not another:
        found = supplier_party.likely(ctx.db, ctx.tenant_id, offer)
        if found:
            # said as it is: a plain refusal would drop the names on the page
            raise SaidRefusal(
                _LIKELY.format(names=", ".join(name for _, name in found))
            )
    reach = tuple(
        Reach(channel, value)
        for channel, value in (("email", offer.email), ("phone", offer.phone))
        if value
    )
    try:
        party_id = make_company(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            company=NewCompany(name=offer.name, reach=reach, confirmed_new=another),
        )
    except PossibleDouble:
        raise ActionRefused(_DOUBLE) from None
    except PartyInvariantError:
        raise ActionRefused(_REACH) from None
    terms = SupplierTerms(
        tenant_id=ctx.tenant_id,
        supplier=party_id,
        payment_days=int(values["payment_days"]),
    )
    ctx.db.add(terms)
    ctx.db.flush()
    _link(ctx, offer, terms)


def take_known(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    _may_take(ctx)
    offer = _offer(ctx, record_id, OfferStanding.WAITING)
    terms = ctx.db.scalar(
        select(SupplierTerms).where(
            SupplierTerms.tenant_id == ctx.tenant_id,
            SupplierTerms.id == UUID(str(values["known"])),
        )
    )
    if terms is None:
        raise ActionRefused(_GONE)
    _link(ctx, offer, terms)


def noted(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    """The change was read; the party here is changed by hand, if at all."""
    offer: SupplierOffer = _offer(ctx, record_id, OfferStanding.CHANGED)
    offer.standing = OfferStanding.ACCEPTED


def undo(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    """End a wrong match, with the reason; the offer waits again. A supplier
    made from it stays."""
    from dotmac_payables import supplier_share

    _may_take(ctx)
    reason = str(values.get("why") or "").strip()
    if not reason:
        raise ActionRefused(_REASON)
    if len(reason) > 240:
        raise ActionRefused(_LONG)
    offer = ctx.db.get(SupplierOffer, record_id, with_for_update=True)
    if offer is None or offer.tenant_id != ctx.tenant_id or offer.supplier is None:
        raise ActionRefused(_GONE)
    terms = ctx.db.scalar(
        select(SupplierTerms).where(
            SupplierTerms.tenant_id == ctx.tenant_id,
            SupplierTerms.supplier == offer.supplier,
        )
    )
    if terms is None:
        raise ActionRefused(_GONE)
    integrator = supplier_port.integrator()
    if integrator is None:
        raise ActionRefused(_NO_CONNECTION)
    refused = integrator.correct(ctx, offer.installation_id, str(terms.id), reason)
    if refused:
        raise ActionRefused(
            _NOT_UNDONE if refused == "not_permitted" else _NO_CONNECTION
        )
    offer.supplier = None
    offer.standing = OfferStanding.WAITING
    supplier_share.touch(ctx.db, ctx.tenant_id, terms.id)


def likely_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The suppliers a waiting offer is likely to be."""
    if not ctx.can("payables.supplier.read"):
        return ()
    offer = ctx.db.get(SupplierOffer, UUID(record_id))
    if (
        offer is None
        or offer.tenant_id != ctx.tenant_id
        or offer.standing != OfferStanding.WAITING
    ):
        return ()
    found = supplier_party.likely(ctx.db, ctx.tenant_id, offer)
    return tuple(
        Entry(id=str(party_id), when=ctx.now, who="", text=name, badge="Supplier")
        for party_id, name in found[offset : offset + limit]
    )


def tax_number_note(db: Any, scope: Any, ids: Any, viewer: Any) -> Mapping[UUID, str]:
    return dict.fromkeys(ids, "Not sent: enter it on the company")


def _is(*standings: OfferStanding) -> Any:
    def applies(record: Mapping[str, Any]) -> bool:
        held = record.get("standing")
        return str(getattr(held, "value", held)).lower() in {s.value for s in standings}

    return applies


ACTIONS: Final = (
    action(
        "take_new",
        _words("take_new", "Accept as new"),
        _RIGHT,
        take_new,
        ask=(
            ActionField(
                "payment_days",
                _words("days", "Days to pay"),
                "number",
                required=True,
                value_type="integer",
                min_value=0,
            ),
            ActionField(
                "another",
                _words("another", "This is another company"),
                "checkbox",
            ),
        ),
        refusals=(
            _GONE,
            _DOUBLE,
            _TAKEN,
            _NOT_YOURS,
            _REACH,
            _MATCHED_OTHERWISE,
        ),
        applies_to=_is(OfferStanding.WAITING),
    ),
    action(
        "take_known",
        _words("take_known", "It is this supplier"),
        _RIGHT,
        take_known,
        ask=(
            ActionField(
                "known",
                _words("known", "Supplier"),
                "record",
                record="supplier",
                required=True,
            ),
        ),
        refusals=(_GONE, _TAKEN, _NOT_YOURS, _MATCHED_OTHERWISE),
        applies_to=_is(OfferStanding.WAITING),
    ),
    action(
        "take_as_before",
        _words("take_as_before", "Match as before"),
        _RIGHT,
        take_as_before,
        refusals=(_GONE, _TAKEN, _NOT_YOURS, _NO_EARLIER),
        applies_to=_is(OfferStanding.WAITING),
        confirm=_words(
            "as_before_confirm",
            "Match to the supplier it was matched to on the earlier connection?",
        ),
        bulk=True,
    ),
    action(
        "noted",
        _words("noted", "Noted"),
        _RIGHT,
        noted,
        confirm=_words("noted_confirm", "Mark the change as read?"),
        refusals=(_GONE,),
        applies_to=_is(OfferStanding.CHANGED),
    ),
    action(
        "undo",
        _words("undo", "Undo the match"),
        _RIGHT,
        undo,
        ask=(ActionField("why", _words("undo_reason", "Why"), "text", required=True),),
        refusals=(_GONE, _REASON, _LONG, _NOT_YOURS, _NOT_UNDONE, _NO_CONNECTION),
        applies_to=_is(OfferStanding.ACCEPTED, OfferStanding.CHANGED),
    ),
)

__all__ = [
    "ACTIONS",
    "KIND",
    "likely_entries",
    "noted",
    "take_known",
    "take_new",
    "tax_number_note",
    "undo",
]
