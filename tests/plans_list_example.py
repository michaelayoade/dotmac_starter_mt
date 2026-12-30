"""A Plans-like list, declared the way an app declares one (made-up data).

Plans are offers: the speed profile is one relationship away, the site two
(subscription, then its router). Nothing here is a hand-written list: the data
object says what there is, ``list_of`` says what the list shows of it.
"""

# ruff: noqa: E501
from __future__ import annotations

import uuid
from decimal import Decimal

from dotmac_kernel import list_of
from dotmac_kernel.dataset_query import (
    asc,
    counted,
    equals,
    field,
    query_dataset,
    related,
    search,
    through,
)
from dotmac_kernel.datasets import ColumnType
from dotmac_kernel.lists import FilterSpec
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class _Row:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID]


class Profile(_Row, Base):
    __tablename__ = "plan_profiles"
    name: Mapped[str]


class Site(_Row, Base):
    __tablename__ = "plan_sites"
    name: Mapped[str]


class Offer(_Row, Base):
    __tablename__ = "plan_offers"
    name: Mapped[str]
    status: Mapped[str]
    price: Mapped[Decimal]
    __table_args__ = (
        Index("ix_offers_name", "tenant_id", "name"),
        Index("ix_offers_status", "tenant_id", "status"),
        Index("ix_offers_price", "tenant_id", "price"),
    )


class OfferProfile(_Row, Base):
    __tablename__ = "plan_offer_profiles"
    offer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_offers.id"))
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_profiles.id"))
    __table_args__ = (Index("ix_offer_profiles_offer", "tenant_id", "offer_id"),)


class Router(_Row, Base):
    __tablename__ = "plan_routers"
    site_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plan_sites.id"))


class Subscription(_Row, Base):
    __tablename__ = "plan_subscriptions"
    offer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_offers.id"))
    router_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plan_routers.id"))
    status: Mapped[str]
    __table_args__ = (Index("ix_subscriptions_offer", "tenant_id", "offer_id"),)


STATUSES = (
    ("active", T("plans.active", "Active")),
    ("retired", T("plans.retired", "Retired")),
)


def _field(name: str, expression, label: str, *type_, **options):
    return field(name, expression, label, *type_, label_id=f"plans.f.{name}", **options)


def _named(code: str, model, permission: str):
    """The data a filter's choices come from: a record's key and its name."""
    return query_dataset(
        code=code,
        label=code,
        permission=permission,
        model=model,
        organisation=model.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(_field("id", model.id, "Id"), _field("name", model.name, "Name")),
    )


PLAN_DATA = query_dataset(
    code="plans.offers",
    label="Plans",
    permission="plans.read",
    export_permission="plans.export",
    model=Offer,
    organisation=Offer.tenant_id,
    key="id",
    every_reader_sees_all=True,
    order=(asc("name"),),
    fields=(
        _field("id", Offer.id, "Id"),
        _field("name", Offer.name, "Name"),
        _field("status", Offer.status, "Status", ColumnType.CHOICE, choices=STATUSES),
        _field(
            "price",
            Offer.price,
            "Price",
            ColumnType.MONEY,
            permission="plans.price",
            private=False,
        ),
    ),
    counts=(
        counted(
            "subscribers",
            "Subscribers",
            via=Subscription.offer_id,
            organisation=Subscription.tenant_id,
            permission="subscriptions.read",
            where=Subscription.status == "active",
            label_id="plans.f.subscribers",
        ),
    ),
    filters=(
        search("search", "name"),
        equals("status"),
        related(
            "profile",
            through(
                Offer.id,
                OfferProfile.offer_id,
                organisation=OfferProfile.tenant_id,
                permission="network.read",
            ),
            end=OfferProfile.profile_id,
            record="plans.profiles",
        ),
        related(
            "site",
            through(
                Offer.id,
                Subscription.offer_id,
                organisation=Subscription.tenant_id,
                permission="subscriptions.read",
                where=Subscription.status == "active",
            ),
            through(
                Subscription.router_id,
                Router.id,
                organisation=Router.tenant_id,
                permission="network.read",
            ),
            end=Router.site_id,
            permission="sites.read",
            record="plans.sites",
        ),
    ),
)

PROFILE_DATA = _named("plans.profiles", Profile, "network.read")
SITE_DATA = _named("plans.sites", Site, "sites.read")
DATA = {d.code: d for d in (PLAN_DATA, PROFILE_DATA, SITE_DATA)}

PLANS = list_of.list_of(
    PLAN_DATA,
    title=T("plans.title", "Plans"),
    route="plans",
    columns=("name", "status", "price", "subscribers"),
    sortable=("price",),
    link="/plans/{id}",
    filters=(
        "status",
        FilterSpec(
            "profile",
            T("plans.f.profile", "Speed profile"),
        ),
        FilterSpec("site", T("plans.f.site", "Site")),
    ),
    tabs=("status",),
    export_permission="plans.export",
)


#: What the test database is given for these tables.
def statements() -> list[str]:
    made = [
        "CREATE TABLE plan_profiles (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, name text NOT NULL)",
        "CREATE TABLE plan_sites (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, name text NOT NULL)",
        "CREATE TABLE plan_offers (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, name text NOT NULL, status text NOT NULL, price numeric NOT NULL)",
        "CREATE TABLE plan_offer_profiles (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, offer_id uuid NOT NULL REFERENCES plan_offers, profile_id uuid NOT NULL REFERENCES plan_profiles)",
        "CREATE TABLE plan_routers (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, site_id uuid REFERENCES plan_sites)",
        "CREATE TABLE plan_subscriptions (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, offer_id uuid NOT NULL REFERENCES plan_offers, router_id uuid REFERENCES plan_routers, status text NOT NULL)",
        "CREATE INDEX ix_offers_name ON plan_offers (tenant_id, name)",
        "CREATE INDEX ix_offers_status ON plan_offers (tenant_id, status)",
        "CREATE INDEX ix_offer_profiles_offer ON plan_offer_profiles (tenant_id, offer_id)",
        "CREATE INDEX ix_subscriptions_offer ON plan_subscriptions (tenant_id, offer_id)",
    ]
    for table in (
        "profiles",
        "sites",
        "offers",
        "offer_profiles",
        "routers",
        "subscriptions",
    ):
        made += [
            f"ALTER TABLE plan_{table} ENABLE ROW LEVEL SECURITY",
            f"CREATE POLICY t_{table} ON plan_{table} USING (tenant_id = nullif(current_setting('app.current_tenant', true), '')::uuid)",
            f"GRANT SELECT ON plan_{table} TO app_user",
        ]
    return made
