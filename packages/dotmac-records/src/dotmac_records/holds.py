"""Legal holds on screen: the list of them, "Place a legal hold" and "Lift the
hold". A hold is on a person or company, on a record series, or on everything;
`service.holds_over` is what every removal by time asks."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Any, Final, cast
from uuid import UUID, uuid4

from dotmac_kernel import record_kind
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.models import Party, PartyRoleGrant, UserCredential
from dotmac_kernel.page_lookups import seen_records
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import or_, select

from dotmac_records import service
from dotmac_records.comments import SETTINGS_DOMAIN
from dotmac_records.contracts import HoldCaseDefinition, HoldTargetDefinition
from dotmac_records.models import LegalHoldCase, LegalHoldTarget, RecordSeriesVersion

PLACE: Final = "records.hold.place"
LIFT: Final = "records.hold.lift"
RIGHTS: Final = (
    PermissionSpec(PLACE, "Place a legal hold.", ("admin",), sensitive=True),
    PermissionSpec(LIFT, "Lift a legal hold.", ("admin",), sensitive=True),
)

REVIEW_DAYS: SettingSpec[int] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="hold_review_days",
    value_type=SettingValueType.integer,
    default=365,
    min_value=1,
    max_value=3650,
    label="Days until a new legal hold is to be reviewed",
    description="Used where no review day is given. Nothing happens on that day.",
)
register_specs([REVIEW_DAYS])

_NOT_THERE = LocalizedText("records.hold.not_there", "That choice isn't there.")
_NOT_OPEN = LocalizedText("records.hold.not_open", "That hold is not open.")
#: How many the search shows at once (the party data has its own number).
_SHOWN: Final = 50


def _word(code: str, label: str) -> LocalizedText:
    return LocalizedText(f"records.hold.{code}", label)


#: party's own data: it says who may see whom
_PARTIES: Final = "party.party"
_SEE_ALL: Final = "party.see_all"
#: where each record party shows a person through says the right to read it
_OPENERS: Final = "party.openers"
ABOUT_HELP: Final = _word(
    "ask.about.help",
    "A hold on a person also stops the whole recycle bin and every removal that "
    "can't say whom it is about. If somebody isn't offered, you may not see them: "
    "a super administrator can place that hold, or you can hold everything.",
)
_ALL: Final = (service.EVERYTHING, "Everything in this company")


def asked_rights() -> tuple[str, ...]:
    """Every right the holds' page asks. The search for a person is party's own
    data, so what that data asks is looked up here too, or it is "no" for
    everybody: without ``see_all``, people show only through records the person
    may read."""
    try:
        through = active_contributions(_OPENERS)
    except ContributionError:  # party isn't composed
        through = ()
    seen = (f"{_PARTIES}.read", _SEE_ALL, *(cast(Any, o).read_right for o in through))
    return (PLACE, LIFT, *rights_where_installed(*seen)())


def _series(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(
            RecordSeriesVersion.series_code,
            RecordSeriesVersion.version,
            RecordSeriesVersion.name,
        )
        .where(RecordSeriesVersion.tenant_id == ctx.tenant_id)
        .order_by(RecordSeriesVersion.name, RecordSeriesVersion.version)
    ).all()
    return [
        (f"series:{version}:{code}", f"Record series: {name} ({version})")
        for code, version, name in rows
    ]


def _staff(
    ctx: ListContext, words: str, ids: tuple[str, ...]
) -> tuple[tuple[tuple[str, str], ...], bool]:
    """Without the party module: whoever is or was staff or has a sign-in here
    (a leaver may have no role left), never every person."""
    query = (
        select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == ctx.tenant_id,
            or_(
                Party.id.in_(
                    select(PartyRoleGrant.party_id).where(
                        PartyRoleGrant.tenant_id == ctx.tenant_id
                    )
                ),
                Party.id.in_(
                    select(UserCredential.party_id).where(
                        UserCredential.tenant_id == ctx.tenant_id
                    )
                ),
            ),
        )
        .order_by(Party.display_name, Party.id)
        .limit(_SHOWN + 1)
    )
    if words:
        query = query.where(Party.display_name.icontains(words, autoescape=True))
    if ids:
        query = query.where(Party.id.in_([UUID(one) for one in ids]))
    rows = ctx.db.execute(query).all()
    return tuple((str(p), name) for p, name in rows[:_SHOWN]), len(rows) > _SHOWN


def _parties(
    ctx: ListContext, words: str = "", ids: tuple[str, ...] = ()
) -> tuple[list[tuple[str, str]], bool]:
    """Persons and companies the person placing may see, switched off too."""
    found = seen_records(ctx, _PARTIES, words, ids) or _staff(ctx, words, ids)
    return [(f"party:{one}", name) for one, name in found[0]], found[1]


class _About:
    """The "on whom or what" box: a search, so nobody is cut off."""

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        return [_ALL, *_series(ctx), *_parties(ctx)[0]]

    def more(self, ctx: ListContext) -> bool:
        return _parties(ctx)[1]

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        needle = words.strip().lower()
        fixed = [one for one in (_ALL, *_series(ctx)) if needle in one[1].lower()]
        return [*fixed, *_parties(ctx, words.strip())[0]]

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        fixed = dict((_ALL, *_series(ctx)))
        found = [(value, fixed[value]) for value in values if value in fixed]
        ids = []
        for value in values:
            how, _, rest = value.partition(":")
            if how == "party" and _is_id(rest):
                ids.append(rest)
        if ids:
            found += _parties(ctx, ids=tuple(ids))[0]
        return found


def _is_id(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _target(about: str) -> tuple[HoldTargetDefinition, str]:
    """What the choice covers, and its words."""
    how, _, rest = about.partition(":")
    if how == "series":
        version, _, code = rest.partition(":")
        return (
            HoldTargetDefinition(series_code=code, series_version=int(version)),
            f"Record series {code} ({version})",
        )
    snapshot: dict[str, object] = {
        "about": service.EVERYTHING if about == service.EVERYTHING else [rest]
    }
    fingerprint = hashlib.sha256(
        json.dumps(snapshot, sort_keys=True).encode()
    ).hexdigest()
    target = HoldTargetDefinition(
        cohort_fingerprint=fingerprint, cohort_snapshot=snapshot
    )
    return target, "Everything"


def _place(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    about = str(values["about"])
    offered = dict(_About().named(ctx, [about]))
    if about not in offered:
        raise ActionRefused(_NOT_THERE)
    target, _ = _target(about)
    given = values.get("review_day")
    if given:
        day = given if isinstance(given, date) else date.fromisoformat(str(given))
        review_at = datetime.combine(day, time(), company_zone(ctx.db, ctx.tenant_id))
    else:
        days = int(resolve(ctx.db, REVIEW_DAYS, tenant_id=ctx.tenant_id))
        review_at = ctx.now + timedelta(days=days)
    actor = UUID(ctx.actor_id)
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    case = service.open_hold_case(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=HoldCaseDefinition(
            case_code=f"H-{today:%Y%m%d}-{uuid4().hex[:6]}",
            authority=offered[about],
            reason=str(values["why"]).strip(),
            responsible_officer=actor,
            review_at=review_at,
        ),
        recorded_at=ctx.now,
    )
    service.place_hold(
        ctx.db,
        tenant_id=ctx.tenant_id,
        case_id=case.id,
        command=target,
        actor_id=actor,
        recorded_at=ctx.now,
    )
    return case.id


def _lift(ctx: ListContext, case_id: UUID, values: Mapping[str, Any]) -> None:
    case = ctx.db.scalar(
        select(LegalHoldCase)
        .where(LegalHoldCase.tenant_id == ctx.tenant_id, LegalHoldCase.id == case_id)
        .with_for_update()
    )
    if case is None or case.status != "open":
        raise ActionRefused(_NOT_OPEN)
    actor, reason = UUID(ctx.actor_id), str(values["why"]).strip()
    for target_id in ctx.db.scalars(
        select(LegalHoldTarget.id).where(
            LegalHoldTarget.tenant_id == ctx.tenant_id,
            LegalHoldTarget.case_id == case.id,
            LegalHoldTarget.released_at.is_(None),
        )
    ).all():
        service.release_hold_target(
            ctx.db,
            tenant_id=ctx.tenant_id,
            target_id=target_id,
            actor_id=actor,
            reason=reason,
            recorded_at=ctx.now,
        )
    case.status = "lifted"
    case.released_at, case.released_by, case.release_reason = ctx.now, actor, reason
    ctx.db.flush()


_REASON = ActionField("why", _word("ask.why", "Reason"), required=True, max_length=2000)

ACTIONS: Final = (
    record_kind.action(
        "place",
        _word("place", "Place a legal hold"),
        PLACE,
        _place,
        ask=(
            _REASON,
            ActionField(
                "about",
                _word("ask.about", "On whom or what"),
                kind="select",
                required=True,
                options=_About(),
                help=ABOUT_HELP,
            ),
            ActionField(
                "review_day", _word("ask.review_day", "Review on"), kind="date"
            ),
        ),
        refusals=(_NOT_THERE,),
        on="list",
    ),
    record_kind.action(
        "lift",
        _word("lift", "Lift the hold"),
        LIFT,
        _lift,
        ask=(_REASON,),
        applies_to=lambda record: record.get("status") == "open",
        unavailable=_NOT_OPEN,
        refusals=(_NOT_OPEN,),
        confirm_self=True,
    ),
)


def stops_column(
    db: Any, scope: Any, ids: Sequence[UUID], viewer: Any
) -> dict[UUID, str]:
    """What each hold of a page stops, worked out from what it names."""
    cases = [UUID(str(one)) for one in ids]
    return service.hold_stops(db, scope.tenant_id, cases)


__all__ = [
    "ACTIONS",
    "LIFT",
    "PLACE",
    "REVIEW_DAYS",
    "RIGHTS",
    "asked_rights",
    "stops_column",
]
