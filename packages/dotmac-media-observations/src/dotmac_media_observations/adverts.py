"""What the networks reported, to be read: each advert, set and campaign of
theirs as a record with its daily figures, and the same handed to whoever
keeps campaigns. Read only: nothing here makes or changes an advert."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kind,
    moment,
    none,
    removed_only,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_media_observations.models import (
    CurrentEntity,
    CurrentHierarchy,
    CurrentMetric,
    MetricDefinition,
    MetricFact,
    MetricPeriod,
)

__all__ = ["ADVERT", "LINK_POINT", "READ", "SOURCE", "SPEND", "total"]

#: ``Partner(code, source)``; ``source.linked(db, tenant_id, identities, can)``
#: gives the name of what each identity is linked to; unlinked ones are left out.
LINK_POINT: Final = "media_observations.links"

READ: Final = "media_observations.advert.read"
#: A longer period would be counted again beside its days; a day with a change
#: of clocks has 25 hours.
#: Without it a reader of adverts sees counts, not money.
SPEND: Final = "media_observations.advert.spend"
_A_DAY: Final = timedelta(hours=25)
_SEMANTIC: Final = {"impressions": "seen", "clicks": "clicks", "spend": "spend"}
#: ``(network, account, advert reference)``.
Identity = tuple[str, str, str]

_SEEN = Use.LIST | Use.PAGE | Use.FILE | Use.API

existing(
    CurrentEntity,
    kind(
        "advert",
        "Advert",
        read=READ,
        change="media_observations.advert.change",
        lifecycle=none("as the network last reported it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        no_import="the networks report them",
        ends=removed_only("when the observations are replayed"),
    ),
    name=text("Name", 500, uses=_SEEN | Use.SEARCH),
    node_code=text("Level", 80, uses=_SEEN | Use.FILTER),
    state=text("State", 120, uses=_SEEN | Use.FILTER),
    source_system=text("Network", 255, uses=_SEEN | Use.FILTER),
    external_account_ref=text("Account", 255, uses=_SEEN | Use.FILTER),
    entity_ref=text("Reference", 255, uses=_SEEN | Use.SEARCH),
    source_observed_at=moment("Reported", uses=_SEEN | Use.SORT),
)


def _facts(
    db: Any, tenant_id: UUID, systems: Sequence[str]
) -> dict[Identity, dict[tuple[str, datetime, str], Decimal]]:
    """Daily figures by identity; one figure for a day, however many
    connections reported it. A key is ``(figure, day, currency)``."""
    rows = db.execute(
        select(MetricPeriod, MetricFact, MetricDefinition.semantic)
        .join(
            CurrentMetric,
            (CurrentMetric.tenant_id == MetricPeriod.tenant_id)
            & (CurrentMetric.period_id == MetricPeriod.id),
        )
        .join(
            MetricFact,
            (MetricFact.tenant_id == CurrentMetric.tenant_id)
            & (MetricFact.observation_id == CurrentMetric.observation_id),
        )
        .join(
            MetricDefinition,
            (MetricDefinition.tenant_id == MetricPeriod.tenant_id)
            & (MetricDefinition.code == MetricPeriod.metric_code)
            & (MetricDefinition.version == MetricPeriod.metric_version),
        )
        .where(
            MetricPeriod.tenant_id == tenant_id,
            MetricPeriod.source_system.in_(systems),
            MetricDefinition.semantic.in_(tuple(_SEMANTIC)),
        )
        .order_by(CurrentMetric.source_observed_at)
    ).all()
    out: dict[Identity, dict[tuple[str, datetime, str], Decimal]] = {}
    for period, fact, semantic in rows:
        if period.period_end - period.period_start > _A_DAY:
            continue
        value = next(
            (
                v
                for v in (fact.money_amount, fact.count_value, fact.decimal_value)
                if v is not None
            ),
            None,
        )
        if value is None:
            continue
        identity = (
            period.source_system,
            period.external_account_ref,
            period.entity_ref,
        )
        key = (_SEMANTIC[semantic], period.period_start, fact.money_currency or "")
        out.setdefault(identity, {})[key] = Decimal(value)
    return out


def total(
    linked: Sequence[Identity],
    facts: Mapping[Identity, Mapping[tuple[str, Any, str], Decimal]],
    parents: Mapping[Identity, Identity],
) -> dict[str, Any]:
    """The figures of the linked entities, nothing counted twice: an entity
    under a linked one is left out, and one with no figures of its own takes
    those of what is under it. Spend stays per currency."""
    wanted = set(linked)
    children: dict[Identity, list[Identity]] = {}
    for child, parent in parents.items():
        children.setdefault(parent, []).append(child)

    def under_linked(one: Identity) -> bool:
        seen = {one}
        while (one := parents.get(one)) is not None and one not in seen:  # type: ignore[assignment]
            if one in wanted:
                return True
            seen.add(one)
        return False

    counted: list[Identity] = []
    done: set[Identity] = set()

    def walk(one: Identity) -> None:
        if one in done:
            return
        done.add(one)
        if facts.get(one):
            counted.append(one)
            return
        for child in children.get(one, ()):
            walk(child)

    for one in sorted(wanted):
        if not under_linked(one):
            walk(one)
    out: dict[str, Any] = {}
    for one in counted:
        for (figure, _day, currency), value in facts[one].items():
            if figure == "spend":
                if currency:
                    spend = out.setdefault("spend", {})
                    spend[currency] = spend.get(currency, Decimal(0)) + value
            else:
                out[figure] = out.get(figure, 0) + int(value)
    return out


def _coverage(db: Any, tenant_id: UUID, systems: Sequence[str]) -> dict[Identity, str]:
    """What the reader says it does not give of an entity, in its own words."""
    rows = db.scalars(
        select(CurrentEntity).where(
            CurrentEntity.tenant_id == tenant_id,
            CurrentEntity.source_system.in_(systems),
        )
    )
    return {
        (row.source_system, row.external_account_ref, row.entity_ref): said
        for row in rows
        if (said := str((row.properties or {}).get("coverage") or ""))
    }


def _given(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    rows = db.scalars(
        select(CurrentEntity).where(
            CurrentEntity.tenant_id == scope.tenant_id, CurrentEntity.id.in_(ids)
        )
    )
    return {row.id: str((row.properties or {}).get("coverage") or "") for row in rows}


def _linked(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """Whose each advert is, by the link kept there: the entity's own, or that of
    one above it. Never by a shared id."""
    try:
        sources = [one.target for one in active_contributions(LINK_POINT)]  # type: ignore[attr-defined]
    except ContributionError:
        sources = []
    if not sources:
        return {}
    rows = list(
        db.scalars(
            select(CurrentEntity).where(
                CurrentEntity.tenant_id == scope.tenant_id, CurrentEntity.id.in_(ids)
            )
        )
    )
    parents = {
        (row.source_system, row.external_account_ref, row.child_entity_ref): (
            row.source_system,
            row.external_account_ref,
            row.parent_entity_ref,
        )
        for row in db.scalars(
            select(CurrentHierarchy).where(
                CurrentHierarchy.tenant_id == scope.tenant_id,
                CurrentHierarchy.source_system.in_(
                    sorted({row.source_system for row in rows})
                ),
            )
        )
    }
    chains: dict[Any, list[Identity]] = {}
    for row in rows:
        one = (row.source_system, row.external_account_ref, row.entity_ref)
        chain = [one]
        while (one := parents.get(one)) is not None and one not in chain:  # type: ignore[assignment]
            chain.append(one)
        chains[row.id] = chain
    wanted = sorted({one for chain in chains.values() for one in chain})
    names: dict[Identity, str] = {}
    for source in sources:
        names.update(source.linked(db, scope.tenant_id, wanted, viewer.holds))
    return {
        key: next((names[one] for one in chain if one in names), "Not linked")
        for key, chain in chains.items()
    }


class _Source:
    """What ``campaigns.adverts`` asks."""

    def offered(self, db: Any, tenant_id: UUID) -> list[tuple[str, ...]]:
        rows = db.scalars(
            select(CurrentEntity)
            .where(
                CurrentEntity.tenant_id == tenant_id,
                CurrentEntity.disposition != "deleted",
            )
            .order_by(CurrentEntity.source_system, CurrentEntity.name)
        )
        return [
            (
                str(row.id),
                f"{row.name or row.entity_ref} ({row.source_system}, {row.node_code})",
                row.source_system,
                row.external_account_ref,
                row.entity_ref,
                row.name or "",
            )
            for row in rows
        ]

    def figures(
        self,
        db: Any,
        tenant_id: UUID,
        groups: Mapping[Any, Sequence[Identity]],
        can: Callable[[str], bool],
    ) -> dict[Any, dict[str, Any]]:
        """Each group's figures; the networks' facts are read once for all."""
        systems = sorted({one[0] for linked in groups.values() for one in linked})
        parents = {
            (row.source_system, row.external_account_ref, row.child_entity_ref): (
                row.source_system,
                row.external_account_ref,
                row.parent_entity_ref,
            )
            for row in db.scalars(
                select(CurrentHierarchy).where(
                    CurrentHierarchy.tenant_id == tenant_id,
                    CurrentHierarchy.source_system.in_(systems),
                )
            )
        }
        facts = _facts(db, tenant_id, systems)
        notes = _coverage(db, tenant_id, systems)
        out = {}
        for key, linked in groups.items():
            found = total(linked, facts, parents)
            if not can(SPEND):
                found.pop("spend", None)
            if said := sorted({notes[one] for one in linked if one in notes}):
                found["coverage"] = said
            out[key] = found
        return out


SOURCE: Final = _Source()


def _days(ctx: ListContext, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    row = ctx.db.get(CurrentEntity, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    identity = (row.source_system, row.external_account_ref, row.entity_ref)
    found = _facts(ctx.db, ctx.tenant_id, [row.source_system]).get(identity, {})
    if not ctx.can(SPEND):
        found = {key: value for key, value in found.items() if key[0] != "spend"}
    ordered = sorted(found.items(), key=lambda item: item[0][1], reverse=True)
    words = {"seen": "Seen", "clicks": "Clicks", "spend": "Spend reported"}
    return [
        Entry(
            id=f"{figure}:{day.isoformat()}:{currency}",
            when=day,
            who="",
            text=f"{words[figure]}: {currency} {value:,.2f}"
            if currency
            else f"{words[figure]}: {int(value)}",
        )
        for (figure, day, currency), value in ordered[offset : offset + limit]
    ]


ADVERT: Final = resource(
    CurrentEntity,
    asks_rights=rights_where_installed("media_observations.advert.spend"),
    changes=False,
    computed=(
        computed("linked_campaign", "Campaign", _linked),
        computed("coverage", "What is not given", _given),
    ),
    sections=(
        EntriesSection(
            "figures",
            T("media_observations.figures", "Daily figures"),
            _days,
            read=READ,
        ),
    ),
)
