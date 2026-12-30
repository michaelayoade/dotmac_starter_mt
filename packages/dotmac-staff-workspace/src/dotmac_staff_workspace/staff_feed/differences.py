"""Where the staff another application keeps and the users here disagree, for an
administrator to look at. It reads only: nothing here gives, ends or links
access. A row that concerns an offer leads to it, where the actions are.

"Unknown there" is said only when every staff list in use is known to be whole;
otherwise the list says which one isn't.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import access_holds
from dotmac_kernel.lists import ListContext, ListSpec
from dotmac_kernel.models import Party
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import select

from dotmac_staff_workspace.staff_feed import actions, closing
from dotmac_staff_workspace.staff_feed.records import StaffOffer

LIST: Final = "access_admin.staff_differences"
ROUTE: Final = "staff_differences"
PATH: Final = "/staff-differences"
READ: Final = "access_admin.users.manage"
_OFFER_READ: Final = "staff_workspace.staff_offer.read"
_OFFER_PAGE: Final = "/admin/staff_workspace/staff-offers/"


def _said(code: str, english: str) -> Any:
    return T(f"access_admin.difference.{code}", english)


NOT_LINKED: Final = _said("not_linked", "Employed there, linked to nobody here")
STILL_SIGNS_IN: Final = _said("left", "Left there, still signs in here")
SUSPENDED: Final = _said("suspended", "Suspended there, still signs in here")
SIGN_IN_OFF: Final = _said("sign_in_off", "Employed there, sign-in here off")
GONE: Final = _said("gone", "Linked record gone from their list")
EMAIL: Final = _said("email", "E-mail there differs from the user's here")
UNKNOWN: Final = _said("unknown", "Signs in here, unknown there")
NOT_WHOLE: Final = _said("not_whole", "Their list is not known to be whole")
SOMEBODY: Final = _said("somebody", "Somebody on their list")


class StaffDifferencesReader:
    permissions = frozenset({_OFFER_READ})

    def _all(self, ctx: ListContext) -> list[dict[str, Any]]:
        db, tenant = ctx.db, ctx.tenant_id
        connections = closing.in_use(db, tenant)
        # a connection replaced or switched off says nothing any more
        offers = [
            offer
            for offer in db.scalars(
                select(StaffOffer).where(StaffOffer.tenant_id == tenant)
            )
            if offer.installation_id in connections
        ]
        if not offers:
            return []
        today = closing.today_of(db, tenant, ctx.now)
        linked: dict[UUID, list[StaffOffer]] = {}
        for offer in offers:
            if offer.user_party_id is not None:
                linked.setdefault(offer.user_party_id, []).append(offer)
        # only who signs in as staff is named from this side: never a customer,
        # a company's contact or a portal contractor
        users = {
            party.id: party
            for party in db.scalars(
                select(Party).where(
                    Party.tenant_id == tenant,
                    Party.id.in_(list(linked)),
                    actions._signs_in_here(tenant),
                )
            )
        }
        sources = {
            one: closing.source_of(db, tenant, one)
            for one in {offer.installation_id for offer in offers}
        }
        rows: list[dict[str, Any]] = []

        def row(
            key: str,
            what: Any,
            name: str,
            *,
            source: str = "",
            there: str = "",
            here: str = "",
            href: str = "",
        ) -> None:
            rows.append(
                {
                    "id": key,
                    "person": {"label": name, "href": href},
                    "difference": what.fallback,
                    "there": there,
                    "here": here,
                    "source": source,
                }
            )

        # what their list says of a person is the offer's to show
        seen = ctx.can(_OFFER_READ)

        def about(
            offer: StaffOffer, code: str, what: Any, *, there: str, here: str
        ) -> None:
            row(
                f"{offer.id}:{code}",
                what,
                offer.name if seen else SOMEBODY.fallback,
                source=sources[offer.installation_id],
                there=there if seen else "",
                here=here,
                href=f"{_OFFER_PAGE}{offer.id}" if seen else "",
            )

        for offer in offers:
            if offer.user_party_id is not None:
                if offer.standing == "gone":
                    user = users.get(offer.user_party_id)
                    about(
                        offer,
                        "gone",
                        GONE,
                        there="gone",
                        here=user.display_name if user else "",
                    )
            elif offer.standing == "employed" and closing.still_here(offer, today):
                about(offer, "not_linked", NOT_LINKED, there=offer.email or "", here="")

        for party_id, held in linked.items():
            user = users.get(party_id)
            stays = [o for o in held if closing.still_here(o, today)]
            hold = access_holds.current(db, tenant, party_id)
            signs_in = (
                user is not None
                and user.is_active
                and not (hold is not None and not hold.read_only)
            )
            # as closing does: a leaving counts once its last day is over, and
            # one employment that goes on keeps them here
            over = [o for o in held if closing.leaving(o, today)]
            if signs_in and not stays and over:
                about(over[0], "left", STILL_SIGNS_IN, there="left", here="signs in")
            elif signs_in and stays and all(o.standing == "suspended" for o in stays):
                about(
                    stays[0],
                    "suspended",
                    SUSPENDED,
                    there="suspended",
                    here="signs in",
                )
            working = [o for o in stays if o.standing != "suspended"]
            if working and not signs_in:
                about(
                    working[0],
                    "sign_in_off",
                    SIGN_IN_OFF,
                    there="employed",
                    here="sign-in off",
                )
            if user is None:
                continue
            for offer in stays:
                there = (offer.email or "").strip()
                here = (user.email or "").strip()
                if there and there.casefold() != here.casefold():
                    about(offer, "email", EMAIL, there=there, here=here)

        unwhole = [one for one in sources if not closing.known_whole(db, tenant, one)]
        for one in unwhole:
            row(f"{one}:not_whole", NOT_WHOLE, sources[one], source=sources[one])
        if not unwhole:
            for party_id, name, _ in actions.linked_to_nobody(db, tenant):
                row(
                    f"{party_id}:unknown",
                    UNKNOWN,
                    name,
                    here="signs in",
                    href="/admin/access/users",
                )
        return rows

    def _sorted(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return sorted(
            self._all(ctx),
            key=lambda r: (r["person"]["label"].casefold(), r["id"]),
            reverse=query.sort_dir == "desc",
        )

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._sorted(ctx, query)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._all(ctx))

    def rows(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[Any]:
        return self._sorted(ctx, query)[:limit]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [r["id"] for r in self._sorted(ctx, query)[:limit]]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        return {r["id"]: r for r in self._all(ctx) if r["id"] in ids}


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    name = T(f"access_admin.col.{key}", label)
    return ColumnSpec(key, name, True, kind=kind, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    LIST,
    (
        _column("person", "Person", "record_link", sortable=True, priority=1),
        _column("difference", "Difference", priority=1),
        _column("there", "There", priority=2),
        _column("here", "Here", priority=2),
        _column("source", "From", priority=3),
    ),
    default_sort="person",
    page_size=50,
    page_sizes=(25, 50, 100),
)

LIST_SPEC: Final = ListSpec(
    code=LIST,
    title=T("access_admin.list.staff_differences", "Staff differences"),
    route=ROUTE,
    read=READ,
    columns=LIST,
    reader=StaffDifferencesReader(),
)

__all__ = ["CATALOGUE", "LIST", "LIST_SPEC", "PATH", "READ", "ROUTE"]
