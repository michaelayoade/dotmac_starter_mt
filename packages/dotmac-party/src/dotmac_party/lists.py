"""The lists of persons, companies and contact ways, drawn from declarations.

``party.party`` is the one picker: a field or question that names
``record="party.party"`` offers it, so forms, imports and search show the same
persons and companies, and only those behind a running record the person may
see. Nothing here makes a person: one is made with the record it is for.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import channels, party_held
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import (
    among,
    asc,
    company_today,
    computed,
    equals,
    field,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import STAFF, ColumnType, Use, Viewer
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.models import Party
from dotmac_kernel.page_addresses import set_kind_page
from dotmac_kernel.record_kind import action, form, record_kind
from dotmac_kernel.records import RecordSpec, record_slot
from dotmac_kernel.web_surfaces import LocalizedText as T
from fastapi import APIRouter
from sqlalchemy.orm import aliased

from dotmac_party import directory, openers
from dotmac_party.contracts import (
    BOTH_CUSTOMERS,
    BOTH_ON_STAFF,
    KEEP_THE_OTHER,
    NOT_YOURSELF,
    OWN_MERGE,
    SIGNS_IN,
    TWICE,
    ContactConsentStatus,
    MergeRefused,
    PartyChangeRefused,
    PartyInvariantError,
    PartyMergeRefused,
    PartyNotFound,
    PartyRetireRefused,
    PartyStillHeld,
)
from dotmac_party.models import (
    CompanyContact,
    PartyContactPoint,
    PartyIdentity,
    PartyMerge,
)

READ: Final = "party.party.read"
WAYS_READ: Final = "party.contact_point.read"
SEE_ALL: Final = openers.SEE_ALL

_KINDS: Final = (
    ("person", T("party.type.person", "Person")),
    ("organization", T("party.type.company", "Company")),
)
_YES_NO: Final = (("true", T("party.yes", "Yes")), ("false", T("party.no", "No")))
_METADATA = sa.MetaData()


def _records(opener: Any) -> sa.Table:
    """The opener's records, as a table a list's condition may read."""
    key = f"{opener.schema}.{opener.table}"
    found = _METADATA.tables.get(key)
    if found is None:
        found = sa.Table(
            opener.table,
            _METADATA,
            sa.Column("id", sa.Uuid()),
            sa.Column("tenant_id", sa.Uuid()),
            sa.Column(opener.party_column, sa.Uuid()),
            sa.Column(opener.state_column, sa.String()),
            schema=opener.schema,
        )
    return found


def _running(source: Any, party: Any, tenant: Any) -> sa.ColumnElement[bool]:
    """A record of ``source`` that has not ended points at ``party``."""
    records = _records(source)
    dated = []
    for name, within in (
        (getattr(source, "first_day_column", ""), sa.sql.operators.le),
        (getattr(source, "last_day_column", ""), sa.sql.operators.ge),
    ):
        if name:
            if name not in records.c:
                records.append_column(sa.Column(name, sa.Date()))
            dated.append(within(records.c[name], company_today()))
    return sa.exists(
        sa.select(records.c.id).where(
            records.c.tenant_id == tenant,
            records.c[source.party_column] == party,
            sa.cast(records.c[source.state_column], sa.String).not_in(
                list(source.ended)
            ),
            *dated,
        )
    )


def _behind(viewer: Viewer, party: Any, tenant: Any) -> sa.ColumnElement[bool]:
    """A running record the viewer may see points at ``party``."""
    return sa.or_(
        sa.false(),
        *(
            _running(opener, party, tenant)
            for opener in openers.loaded_openers().values()
            if viewer.holds(opener.read_right)
        ),
    )


def company_contacts_seen(viewer: Viewer) -> sa.ColumnElement[bool]:
    """A contact is read by who sees the company's records."""
    return _behind(viewer, CompanyContact.company_party_id, CompanyContact.tenant_id)


def identity_rows_seen(viewer: Viewer) -> sa.ColumnElement[bool]:
    """Identity details are listed to who sees the person's records."""
    return _behind(viewer, PartyIdentity.party_id, PartyIdentity.tenant_id)


def _merged_under(kept: sa.ColumnElement[bool], name: str = "merged_under") -> Any:
    """``(tenant_id, merged_party_id)`` of everything merged, through any chain
    of merges, into a party that ``kept`` picks."""
    chain = (
        sa.select(PartyMerge.tenant_id, PartyMerge.merged_party_id)
        .where(kept)
        # one name each in a statement: the own condition's and a filter's
        .cte(name, recursive=True)
    )
    earlier = aliased(PartyMerge)
    # UNION, not ALL: it ends even if two merges ever named each other
    return chain.union(
        sa.select(earlier.tenant_id, earlier.merged_party_id).where(
            earlier.tenant_id == chain.c.tenant_id,
            earlier.kept_party_id == chain.c.merged_party_id,
        )
    )


def _company_contact_people(viewer: Viewer) -> sa.ColumnElement[bool]:
    """The person of an active contact of a company whose records are seen."""
    return sa.exists(
        sa.select(CompanyContact.id).where(
            CompanyContact.tenant_id == Party.tenant_id,
            CompanyContact.person_party_id == Party.id,
            CompanyContact.active.is_(True),
            company_contacts_seen(viewer),
        )
    )


def _people_seen(viewer: Viewer) -> sa.ColumnElement[bool]:
    """Those seen through their records, and for staff also their names only of
    the colleagues who are named (`openers.Named`) and of the persons who are a
    seen company's contacts. The right of the list is what that asks; phones,
    identity details and merges go by records alone."""
    seen = _seen_through_records(viewer)
    if viewer.audience != STAFF:
        return seen
    return sa.or_(
        seen,
        _company_contact_people(viewer),
        *(_running(n, Party.id, Party.tenant_id) for n in openers.loaded_names()),
    )


def _seen_through_records(viewer: Viewer) -> sa.ColumnElement[bool]:
    """Whoever may see the one kept may see the earlier record: its name is what
    that adds. Every list on its page asks its own right, and phones and e-mails
    left there stay hidden (`_ways_seen`)."""
    under = _merged_under(
        _behind(viewer, PartyMerge.kept_party_id, PartyMerge.tenant_id)
    )
    return sa.or_(
        _behind(viewer, Party.id, Party.tenant_id),
        sa.exists(
            sa.select(under.c.merged_party_id).where(
                under.c.tenant_id == Party.tenant_id,
                under.c.merged_party_id == Party.id,
            )
        ),
    )


def _ways_of_contacts(viewer: Viewer) -> sa.ColumnElement[bool]:
    """Staff who read company contacts, for the active contact of a seen company
    who has no running record that they may not see (D-1433). The condition
    `openers.contact_people` changes them under."""
    if viewer.audience != STAFF or not viewer.holds(openers.CONTACTS_READ):
        return sa.false()
    party, tenant = PartyContactPoint.party_id, PartyContactPoint.tenant_id
    return sa.and_(
        sa.exists(
            sa.select(CompanyContact.id).where(
                CompanyContact.tenant_id == tenant,
                CompanyContact.person_party_id == party,
                CompanyContact.active.is_(True),
                company_contacts_seen(viewer),
            )
        ),
        *(
            sa.not_(_running(opener, party, tenant))
            for opener in openers.loaded_openers().values()
            if not viewer.holds(opener.read_right)
        ),
        # nor somebody only named whose records they may not read; a colleague
        # for nobody
        *(
            sa.not_(_running(n, party, tenant))
            for n in openers.loaded_names()
            if not (n.read_right and viewer.holds(n.read_right))
        ),
    )


def _ways_seen(viewer: Viewer) -> sa.ColumnElement[bool]:
    return sa.or_(
        _behind(viewer, PartyContactPoint.party_id, PartyContactPoint.tenant_id),
        _ways_of_contacts(viewer),
    )


def _no_row_for_a_yes_only(_viewer: Viewer | None) -> sa.ColumnElement[bool]:
    """A number's row that stands only for a yes to offers is no second phone
    number: it is not listed beside the phone row, which says the yes."""
    row, beside = PartyContactPoint, aliased(PartyContactPoint)
    return sa.not_(
        sa.and_(
            row.channel_type.in_(directory._phone_kinds()),
            row.verification_status == directory.CLAIMED,
            row.provider.is_(None),
            sa.or_(
                row.is_active.is_(False),
                sa.exists(
                    sa.select(beside.id).where(
                        beside.tenant_id == row.tenant_id,
                        beside.party_id == row.party_id,
                        beside.normalized_value == row.normalized_value,
                        beside.channel_type == "phone",
                        beside.is_active.is_(True),
                    )
                ),
            ),
        )
    )


def _offers_by(
    db: Any, scope: TenantScope, ids: Any, _viewer: Viewer | None
) -> dict[Any, str]:
    """Beside a phone number: the channels its holder takes offers on."""
    row, said = PartyContactPoint, aliased(PartyContactPoint)
    found = db.execute(
        sa.select(row.id, row.normalized_value, said.channel_type)
        .join(
            said,
            sa.and_(
                said.tenant_id == row.tenant_id,
                said.party_id == row.party_id,
                said.normalized_value == row.normalized_value,
            ),
        )
        .where(
            row.tenant_id == scope.tenant_id,
            row.id.in_(list(ids)),
            row.channel_type == "phone",
            row.is_active.is_(True),
            said.channel_type.in_(directory._phone_kinds()),
            said.is_active.is_(True),
            said.consent_status == ContactConsentStatus.OPTED_IN.value,
        )
        .order_by(said.channel_type)
    )
    names: dict[Any, list[str]] = {}
    for point_id, value, kind in found:
        # a "no" on the number takes it back
        if directory.agreed_to_marketing(db, scope.tenant_id, kind, value):
            names.setdefault(point_id, []).append(channels.channel(kind).name)
    return {point_id: ", ".join(said_on) for point_id, said_on in names.items()}


def _doubles_seen(viewer: Viewer) -> sa.ColumnElement[bool]:
    """Seen, running, and another active one has the same name or the same
    phone or e-mail. Nothing is merged by itself. A record merged away keeps
    what both had as history: it counts for nobody (D-1598)."""
    other, them = aliased(Party), aliased(Party)
    mine, theirs = aliased(PartyContactPoint), aliased(PartyContactPoint)
    same_name = sa.exists(
        sa.select(other.id).where(
            other.tenant_id == Party.tenant_id,
            other.id != Party.id,
            other.party_type == Party.party_type,
            other.is_active.is_(True),
            sa.func.lower(other.display_name) == sa.func.lower(Party.display_name),
            Party.display_name != directory.UNNAMED,
        )
    )
    same_way = sa.exists(
        sa.select(mine.id)
        .join(
            theirs,
            sa.and_(
                theirs.tenant_id == mine.tenant_id,
                theirs.normalized_value == mine.normalized_value,
                theirs.party_id != mine.party_id,
            ),
        )
        .join(
            them,
            sa.and_(them.tenant_id == theirs.tenant_id, them.id == theirs.party_id),
        )
        .where(
            mine.tenant_id == Party.tenant_id,
            mine.party_id == Party.id,
            them.is_active.is_(True),
            theirs.party_id.not_in(
                sa.select(PartyMerge.merged_party_id).where(
                    PartyMerge.tenant_id == theirs.tenant_id
                )
            ),
        )
    )
    return sa.and_(
        _seen_through_records(viewer),
        Party.is_active.is_(True),
        sa.or_(same_name, same_way),
    )


def _merged_into(scope: TenantScope, value: str) -> Any:
    """Those merged into this one, and into those: what the related list on its
    page reads."""
    under = _merged_under(
        sa.and_(
            PartyMerge.tenant_id == scope.tenant_id,
            PartyMerge.kept_party_id == UUID(value),
        ),
        "merged_into",
    )
    return sa.select(under.c.merged_party_id)


def _people(
    code: str,
    label: str,
    right: str,
    own: Any,
    *more: Any,
    page: tuple[Any, ...] = (),
) -> Any:
    return query_dataset(
        code=code,
        label=label,
        permission=right,
        model=Party,
        organisation=Party.tenant_id,
        key="id",
        sees_all=SEE_ALL,
        own=own,
        fields=(
            field("id", Party.id, "Id"),
            field(
                "display_name",
                Party.display_name,
                "Name",
                label_id="parties.display_name",
                uses=Use.LIST | Use.SEARCH | Use.SORT | Use.FILE,
            ),
            field(
                "party_type",
                Party.party_type,
                "Person or company",
                label_id="parties.party_type",
                type=ColumnType.CHOICE,
                choices=_KINDS,
                uses=Use.LIST | Use.FILTER | Use.FILE,
            ),
            field(
                "is_active",
                Party.is_active,
                "Active",
                label_id="parties.is_active",
                type=ColumnType.BOOLEAN,
                choices=_YES_NO,
                # shown: an earlier record stands beside the one of the same name
                uses=Use.LIST | Use.PICK | Use.FILTER,
            ),
        ),
        computed=page,
        filters=(
            search("q", "display_name"),
            equals("party_type"),
            equals("is_active"),
            *more,
        ),
        order=(asc("display_name"), asc("id")),
        title=("display_name",),
        offered=Party.is_active.is_(True),
    )


def _merge_changed(
    db: Any, scope: TenantScope, ids: Any, _viewer: Viewer
) -> dict[Any, str]:
    """On an earlier record: the ids its merge changed, to put a wrong merge
    right by hand. Nothing for anybody else."""
    found = db.execute(
        sa.select(PartyMerge.merged_party_id, PartyMerge.moved_rows).where(
            PartyMerge.tenant_id == scope.tenant_id,
            PartyMerge.merged_party_id.in_(ids),
        )
    )
    return {
        party_id: "; ".join(
            f"{what}: {', '.join(changed)}"
            for what, changed in sorted((moved or {}).items())
            if changed
        )
        for party_id, moved in found
    }


PEOPLE_DATA: Final = _people(
    "party.party",
    "Persons and companies",
    READ,
    _people_seen,
    among("merged_into", _merged_into),
    page=(
        computed(
            "merge_changed",
            "What its merge changed",
            _merge_changed,
            permission=directory.MERGE_RIGHT,
            uses=Use.PAGE,
        ),
    ),
)
DOUBLE_DATA: Final = _people(
    "party.double", "Possible doubles", directory.MERGE_RIGHT, _doubles_seen
)
WAYS_DATA: Final = query_dataset(
    code="party.contact_point",
    label="Phones and e-mails",
    permission=WAYS_READ,
    model=PartyContactPoint,
    organisation=PartyContactPoint.tenant_id,
    key="id",
    sees_all=SEE_ALL,
    own=_ways_seen,
    barred=_no_row_for_a_yes_only,
    computed=(
        computed(
            "offers_by",
            "Agreed to offers by",
            _offers_by,
            label_id="party.way.offers_by",
            uses=Use.LIST,
        ),
    ),
    fields=(
        field("id", PartyContactPoint.id, "Id"),
        field(
            "party_id",
            PartyContactPoint.party_id,
            "Person or company",
            label_id="party_contact_points.party_id",
            record="party.party",
            panel="Phones and e-mails",
            uses=Use.LIST | Use.FILTER,
        ),
        field(
            "channel_type",
            PartyContactPoint.channel_type,
            "Kind",
            label_id="party_contact_points.channel_type",
            uses=Use.LIST | Use.FILTER,
        ),
        field(
            "display_value",
            PartyContactPoint.display_value,
            "Phone or e-mail",
            label_id="party_contact_points.display_value",
            private=False,
            uses=Use.LIST | Use.SEARCH,
        ),
        field(
            "is_active",
            PartyContactPoint.is_active,
            "Active",
            label_id="party_contact_points.is_active",
            type=ColumnType.BOOLEAN,
            choices=_YES_NO,
            uses=Use.LIST | Use.FILTER,
        ),
    ),
    filters=(
        search("q", "display_value"),
        equals("party_id"),
        equals("channel_type"),
        equals("is_active"),
    ),
    order=(asc("party_id"), asc("id")),
    title=("display_value",),
)

_GONE = T("party.gone", "This record was not found")
_DIFFER = T("party.merge.refused", "These two cannot be merged")
_RIGHTS = T("party.change.refused", "Your rights do not cover every record of these")


_WHAT: Final = T("party.merge.what", "What happens")
_SORT: Final = T("party.merge.sort", "Records")
_HOW_MANY: Final = T("party.merge.how_many", "How many")
_OWN_ALONE: Final = T(
    "party.merge.own_alone",
    "Your own record, and nobody else may merge: kept in the history",
)
_FATES: Final = {
    party_held.MOVES: T("party.merge.moves", "Moves to the one that stays"),
    party_held.OWN_RULE: T("party.merge.own_rule", "Goes by its own rule"),
    party_held.STAYS: T("party.merge.stays", "Stays on the earlier record"),
    party_held.STOPS: T("party.merge.stops", "Stops the merge"),
}


def _merge_shown(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    """What merging this one away would do, in counts. It only reads; a press
    is not refused because a count moved, the merge keeps its own rules.
    Without the rights of both, only that: what is counted is theirs."""
    keep = values.get("keep")
    both = tuple(UUID(str(one)) for one in (record_id, keep) if one)
    try:
        missing = openers.missing_to_merge(ctx.db, ctx.tenant_id, both, ctx.can)
    except PartyChangeRefused:
        missing = ["unreadable"]
    columns = (_WHAT.default, _SORT.default, _HOW_MANY.default)
    if missing:
        return Worked(
            columns=columns,
            rows=((_FATES[party_held.STOPS].default, _RIGHTS.default, ""),),
            compared=False,
        )
    found = party_held.foreseen(
        ctx.db, tenant_id=ctx.tenant_id, party_id=UUID(str(record_id))
    )
    # access depends on who stays, so it is known once that is said
    if keep:
        found = [
            *(
                (party_held.STOPS, sort, n)
                for sort, n in directory.access_in_the_way(
                    ctx.db, ctx.tenant_id, UUID(str(keep)), UUID(str(record_id))
                )
            ),
            *found,
        ]
    actor = UUID(ctx.actor_id)
    if keep and actor in (UUID(str(record_id)), UUID(str(keep))):
        if directory.may_merge_own(ctx.db, ctx.tenant_id, actor):
            found = [(party_held.OWN_RULE, _OWN_ALONE.default, 1), *found]
        else:
            found = [(party_held.STOPS, OWN_MERGE.default, 1), *found]
    return Worked(
        columns=columns,
        rows=tuple(
            (_FATES[fate].default, sort, str(count)) for fate, sort, count in found
        ),
        compared=False,
    )


def _merge(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    # the merge locks both itself and refuses on what it then finds
    confirm_worked()
    try:
        directory.merge(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            keep_id=UUID(str(values["keep"])),
            drop_id=record_id,
            reason=str(values.get("why") or ""),
        )
    except PartyNotFound:
        raise ActionRefused(_GONE) from None
    except PartyChangeRefused:
        raise ActionRefused(_RIGHTS) from None
    except PartyStillHeld as held:
        raise SaidRefusal(str(held)) from None
    except PartyMergeRefused as refused:
        raise ActionRefused(refused.why) from None
    except MergeRefused as refused:
        raise SaidRefusal(str(refused)) from None
    except PartyInvariantError:
        raise ActionRefused(_DIFFER) from None


WAYS_CHANGE: Final = "party.contact_point.change"
_NO_WAY = T("party.way.refused", "This is not possible for this phone or e-mail")


def _ways(ctx: ListContext) -> list[tuple[str, str]]:
    """The kinds of address, and each channel whose address is its own."""
    return [
        ("email", T("party.way.email", "E-mail").default),
        ("phone", T("party.way.phone", "Phone").default),
        *(
            (c.code, c.name)
            for c in channels.declared().values()
            if c.address == channels.ACCOUNT and c.code != "push"
        ),
    ]


def _by_record(ctx: ListContext, party_id: UUID, run: Any) -> None:
    """A change from this list goes through a record of theirs the person may
    change, under every right that record asks."""
    try:
        through = openers.through_any(ctx.db, ctx.tenant_id, party_id, ctx.can)
        run(
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            through=through,
        )
    except PartyNotFound:
        raise ActionRefused(_GONE) from None
    except PartyChangeRefused:
        raise ActionRefused(_RIGHTS) from None
    except PartyInvariantError:
        raise ActionRefused(_NO_WAY) from None


def _point(ctx: ListContext, record_id: UUID) -> PartyContactPoint:
    point = ctx.db.get(PartyContactPoint, record_id)
    if point is None or point.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return point


def _on_way(command: Any) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _by_record(
            ctx,
            _point(ctx, record_id).party_id,
            lambda **common: command(ctx.db, contact_point_id=record_id, **common),
        )

    return run


def _change_value(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _by_record(
        ctx,
        _point(ctx, record_id).party_id,
        lambda **common: directory.change_contact_value(
            ctx.db,
            contact_point_id=record_id,
            value=str(values.get("new_value") or ""),
            **common,
        ),
    )


def _add_way(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    party_id = UUID(str(values["whose"]))
    channel, value = str(values["channel"]), str(values.get("new_value") or "")
    _by_record(
        ctx,
        party_id,
        lambda **common: directory.add_contact_value(
            ctx.db, party_id=party_id, channel=channel, value=value, **common
        ),
    )
    found = ctx.db.scalar(
        sa.select(PartyContactPoint.id).where(
            PartyContactPoint.tenant_id == ctx.tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type == channel,
            PartyContactPoint.normalized_value == directory.normalised(channel, value),
        )
    )
    return found


_NEW_VALUE: Final = ActionField(
    "new_value", T("party.way.value", "Phone or e-mail"), required=True
)


def _way_action(code: str, label: str, run: Any, **more: Any) -> Any:
    return action(
        code,
        T(f"party.way.{code}", label),
        WAYS_CHANGE,
        run,
        refusals=(_GONE, _RIGHTS, _NO_WAY),
        **more,
    )


_NO_RETIRE = T("party.retire.refused", "This is not possible for this one")


def _retiring(command: Any) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        try:
            command(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                party_id=record_id,
            )
        except PartyNotFound:
            raise ActionRefused(_GONE) from None
        except PartyChangeRefused:
            raise ActionRefused(_RIGHTS) from None
        except PartyStillHeld as held:
            raise SaidRefusal(str(held)) from None
        except PartyRetireRefused as refused:
            raise ActionRefused(refused.why) from None
        except PartyInvariantError:
            raise ActionRefused(_NO_RETIRE) from None

    return run


_SWITCH_REFUSALS: Final = (_GONE, _RIGHTS, _NO_RETIRE, NOT_YOURSELF, SIGNS_IN)


PEOPLE: Final = record_kind(
    PEOPLE_DATA,
    name=T("party.one", "Person or company"),
    heading=T("party.many", "Persons and companies"),
    address="/party/people",
    unindexed_rows=10_000,
    # who is behind a running record is read by that record's right
    asks_rights=openers.opening_rights,
    state=("display_name", "is_active"),
    filters=(
        FilterSpec(
            "merged_into",
            T("party.merged_into", "Merged into"),
            common=False,
            record="party",
        ),
    ),
    actions=(
        action(
            "retire",
            T("party.retire", "Retire"),
            directory.RETIRE_RIGHT,
            _retiring(directory.retire),
            confirm=T(
                "party.retire.effect",
                "They are offered for nothing new. Keys they made for "
                "themselves end for good",
            ),
            refusals=_SWITCH_REFUSALS,
        ),
        action(
            "bring_back",
            T("party.bring_back", "Bring back"),
            directory.RETIRE_RIGHT,
            _retiring(directory.bring_back),
            confirm=T("party.bring_back.effect", "They can be chosen again"),
            refusals=_SWITCH_REFUSALS,
        ),
    ),
)
WAYS: Final = record_kind(
    WAYS_DATA,
    name=T("party.way.one", "Phone or e-mail"),
    heading=T("party.way.many", "Phones and e-mails"),
    address="/party/contact-ways",
    asks_rights=openers.opening_rights,
    unindexed_rows=10_000,
    state=("display_value", "is_active"),
    create=form(
        WAYS_CHANGE,
        _add_way,
        ask=(
            ActionField(
                "whose",
                T("party.way.whose", "Person or company"),
                kind="record",
                record="party.party",
                required=True,
            ),
            ActionField(
                "channel",
                T("party.way.channel", "Kind"),
                "select",
                options=_ways,
                required=True,
            ),
            _NEW_VALUE,
        ),
        refusals=(_GONE, _RIGHTS, _NO_WAY),
    ),
    actions=(
        _way_action(
            "change",
            "Change",
            _change_value,
            ask=(_NEW_VALUE,),
            confirm=T("party.way.change.effect", "The new value is not verified"),
        ),
        _way_action(
            "verify",
            "Mark as verified",
            _on_way(directory.verify_contact_value),
            confirm=T("party.way.verify.effect", "You have seen it reaches them"),
        ),
        _way_action(
            "make_main",
            "Make main",
            _on_way(directory.make_main_value),
            confirm=T("party.way.make_main.effect", "This becomes the one used first"),
        ),
        _way_action(
            "end",
            "End",
            _on_way(directory.end_contact_value),
            confirm=T("party.way.end.effect", "Nothing more is sent to it"),
            tone="negative",
        ),
    ),
)
DOUBLES: Final = record_kind(
    DOUBLE_DATA,
    name=T("party.double.one", "Possible double"),
    heading=T("party.double.many", "Possible doubles"),
    address="/party/doubles",
    asks_rights=openers.opening_rights,
    unindexed_rows=10_000,
    # what the person decides a merge on: a change to any refuses an older form
    state=("display_name", "party_type", "is_active"),
    actions=(
        action(
            "merge",
            T("party.merge", "Merge into"),
            directory.MERGE_RIGHT,
            _merge,
            ask=(
                ActionField(
                    "keep",
                    T("party.merge.keep", "The one that stays"),
                    kind="record",
                    record="party.party",
                    required=True,
                ),
                ActionField(
                    "why",
                    T("party.merge.reason", "Reason"),
                    kind="textarea",
                    required=True,
                ),
            ),
            confirm=T(
                "party.merge.confirm",
                "This cannot be undone. A merge gives nobody access: it is refused "
                "while the one merged away can sign in to a portal or see "
                "something there that the one staying can't. Their sessions end",
            ),
            refusals=(
                _GONE,
                _DIFFER,
                _RIGHTS,
                KEEP_THE_OTHER,
                BOTH_ON_STAFF,
                BOTH_CUSTOMERS,
                TWICE,
                OWN_MERGE,
            ),
            tone="negative",
            works_out=_merge_shown,
        ),
    ),
)

LISTS: Final = (PEOPLE, WAYS, DOUBLES)


def _load(ctx: ListContext, record_id: str) -> Mapping[str, Any] | None:
    return PEOPLE.declared.spec.reader.records(ctx, [record_id]).get(record_id)


#: The record page of a person or company; other data hangs its own related
#: list on it with ``panel=`` on a field that names ``party.party``.
PERSON_PAGE: Final = "party_party_page"
RECORD: Final = RecordSpec(
    kind="party",
    name=T("party.one", "Person or company"),
    list_code="party.party",
    route=PERSON_PAGE,
    title="display_name",
    facts=PEOPLE.declared.catalogue.code,
    loader=_load,
)
WORDS: Final = (
    _GONE,
    _DIFFER,
    _RIGHTS,
    _NO_WAY,
    _NO_RETIRE,
    _WHAT,
    _SORT,
    _HOW_MANY,
    _OWN_ALONE,
    *_FATES.values(),
    *(w for _, w in (*_KINDS, *_YES_NO)),
)

router = APIRouter(tags=["web"])
for _kind in LISTS:
    _kind.list_slot(router)
set_kind_page("party", "/party/people")
record_slot(
    router,
    "party",
    name=PERSON_PAGE,
    path="/party/people/{record_id}",
    permission=READ,
)

__all__ = [
    "DOUBLES",
    "LISTS",
    "PEOPLE",
    "PERSON_PAGE",
    "RECORD",
    "READ",
    "SEE_ALL",
    "WAYS",
    "WAYS_READ",
    "WORDS",
    "company_contacts_seen",
    "identity_rows_seen",
    "router",
]
