"""Campaigns as a definition: make, choose people, plan, send, pause.

A page campaign is sent once, or again every day, week or month until
stopped. "Add a later message" makes it a series (series.py).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from typing import Any, Final, cast
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotmac_kernel import channels, record_actions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.commands import DONE, Answer, ConflictError, Locked
from dotmac_kernel.consent import suppression_reason
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    choice,
    day,
    existing,
    kept,
    kind,
    lets_go,
    link,
    moment,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    Worked,
)
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import Act, Step, actions_of
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import agreed_addresses, dates, left_out_of_offers
from dotmac_template_studio import service as templates
from sqlalchemy import func, select
from sqlalchemy.orm import object_session

from dotmac_campaigns import (
    approval,
    dated,
    mailing_link,
    series,
    service,
    unanswered,
)
from dotmac_campaigns.audience import NOT_YOURS, RIGHT_SERVICE, take_agreed
from dotmac_campaigns.contracts import (
    CHOOSES_QUIET,
    CampaignKind,
    CampaignStatus,
    ContractError,
    CreateCampaign,
    ObservationKind,
    RecipientStopReason,
    SequenceStep,
    StopRecipient,
    taken_in,
)
from dotmac_campaigns.marketing_models import READ as MARKETING_READ
from dotmac_campaigns.models import (
    Campaign,
    CampaignRecipient,
    CampaignRecipientStep,
    CampaignRevision,
    CampaignStep,
)
from dotmac_campaigns.repeating import arm
from dotmac_campaigns.sender import NO_REPEAT, NOT_SERVICE, still_theirs
from dotmac_campaigns.sending import MESSAGES, Timers, count_unsent, send_unsent_again
from dotmac_campaigns.settings import ADDRESS_DAYS, EVIDENCE_DAYS

_SENT_STAYS = "can't be undone, because messages already sent can't be taken back"

__all__ = ["ACTIONS", "CAMPAIGN", "wire"]

_TOO_LATE: Final = T("campaigns.too_late", "The time to send this has passed")
_NONE_UNSENT: Final = T(
    "campaigns.none_unsent", "No message is left that surely never left"
)
_NOT_NOW: Final = T("campaigns.not_now", "This is not possible now")
_WRONG: Final = T("campaigns.wrong", "Check the time, the zone and the window")
_NOT_THERE: Final = T("campaigns.no_such_recipient", "Nobody there has that address")
_CHANNEL: Final = T(
    "campaigns.connection_not_usable",
    "This connection is off or cannot send this kind of message",
)
_NOBODY: Final = T("campaigns.nobody", "Nobody has said yes on this channel")
_NOBODY_LEFT: Final = T(
    "campaigns.nobody_unanswered",
    "Nobody who didn't answer may be written to on this channel",
)
_NOBODY_CHOSEN: Final = T("campaigns.choose_from_list", "Choose them from a list")
_MARKETING_TEXT: Final = T(
    "campaigns.marketing_text", "That text is written for marketing"
)


_DATE: Final = T(
    "campaigns.date_campaign",
    "A campaign on people's dates is marketing and chooses no years of a private date",
)


class _Repeat(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    DATE = "date"


def _step(
    code: str,
    label: str,
    start: tuple[str, ...],
    to: str,
    right: str = "",
    **more: Any,
) -> Any:
    right = right or f"campaigns.campaign.{code}"
    return action(code, label, right=right, from_states=start, to=to, **more)


#: Held by no role: a step only followed still has to name a right.
SYSTEM_RIGHT: Final = "campaigns.campaign.system"


def _follows(
    code: str,
    label: str,
    start: tuple[str, ...],
    to: str,
    cause: str,
    **more: Any,
) -> Any:
    return _step(code, label, start, to, right=SYSTEM_RIGHT, follows=(cause,), **more)


_ALL: Final = ("draft", "scheduled", "sending", "paused", "failed")
#: The buttons whose function writes the status itself.
_MOVES: Final = (
    "plan",
    "send_now",
    "pause",
    "resume",
    "resume_without",
    "back_to_plan",
    "cancel",
)


def _goes_again(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    """Said before the press: messages given up, however long ago, go again."""
    count, other = count_unsent(ctx.db, ctx.tenant_id, UUID(str(record_id)))
    rows = [("Given up before, sent again now (at most)", str(count))]
    if other:
        rows.append(("Left out: made with other words than approved", str(other)))
    return Worked(
        columns=("", "Messages"),
        rows=tuple(rows),
        compared=False,  # the sending job moves it; the command keeps its rules
    )


existing(
    Campaign,
    # one mailing; the stored name stays "campaign"
    kind(
        "campaign",
        "Mailing",
        read="campaigns.campaign.read",
        change="campaigns.campaign.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                _step(
                    "choose",
                    "Choose people",
                    ("draft",),
                    "",
                    undone_by=(
                        "can't be undone, because another choice is made over "
                        "it while the campaign is a draft"
                    ),
                ),
                _step(
                    "ask_approval",
                    "Ask approval",
                    # paused: a template changed after the yes
                    ("draft", "paused"),
                    "",
                    right="campaigns.campaign.change",
                    undone_by=(
                        "can't be undone, because the request stands with "
                        "Approvals, which answers it"
                    ),
                ),
                # "repeats": the next time of a repeating campaign is planned
                _step(
                    "plan",
                    "Plan",
                    ("draft",),
                    "scheduled",
                    follows=("repeats",),
                    undone_by="cancel",
                ),
                _step(
                    "send_now",
                    "Send now",
                    ("draft",),
                    "scheduled",
                    undone_by=_SENT_STAYS,
                ),
                lets_go(
                    _step(
                        "pause",
                        "Pause",
                        ("scheduled", "sending"),
                        "paused",
                        follows=(
                            "sender_may_not_send",
                            "connection_off",
                            "words_changed",
                            "link_missing",
                            "address_not_set",
                            "stop_missing",
                        ),
                        by_rule=True,
                        undone_by="resume",
                    )
                ),
                # one of the two fits: whether anything had started
                _step(
                    "resume",
                    "Resume",
                    ("paused", "failed"),
                    "sending",
                    undone_by="pause",
                ),
                _step(
                    "resume_without",
                    "Go on without what waited",
                    ("paused",),
                    "sending",
                    right="campaigns.campaign.resume",
                    undone_by="pause",
                ),
                _step(
                    "back_to_plan",
                    "Back to plan",
                    ("paused", "failed"),
                    "scheduled",
                    right="campaigns.campaign.resume",
                    undone_by="pause",
                ),
                # nobody presses these three: sending follows them
                _follows(
                    "begins",
                    "Begins",
                    ("scheduled",),
                    "sending",
                    "first_message",
                    undone_by=_SENT_STAYS,
                ),
                _follows(
                    "finished",
                    "Finished",
                    ("scheduled", "sending", "paused"),
                    "completed",
                    "nothing_left",
                    undone_by=_SENT_STAYS,
                ),
                _follows(
                    "failed",
                    "Failed",
                    ("scheduled", "sending"),
                    "failed",
                    "sending_failed",
                    undone_by=(
                        "can't be undone, because the system records that "
                        "sending failed"
                    ),
                ),
                lets_go(
                    _step(
                        "cancel",
                        "Cancel",
                        _ALL,
                        "cancelled",
                        reason=True,
                        undone_by="can't be undone, because a new mailing is made instead",
                    )
                ),
                # a finished one, for the messages that never left
                _step(
                    "try_unsent",
                    "Send again to those not reached",
                    ("completed",),
                    "sending",
                    right="campaigns.campaign.resume",
                    works_out=_goes_again,
                    undone_by=(
                        "can't be undone, because a message that was sent "
                        "cannot be called back"
                    ),
                ),
                _step(
                    "leave_unknown",
                    "Leave the unknown ones",
                    ("sending", "paused", "failed"),
                    "",
                    right="campaigns.campaign.resume",
                    undone_by=(
                        "can't be undone, because it settles messages whose "
                        "fate is not known as not to be sent again"
                    ),
                ),
                lets_go(
                    _step(
                        "stop_repeating",
                        "Stop repeating",
                        ("scheduled", "sending", "completed", "paused", "failed"),
                        "",
                        undone_by=(
                            "can't be undone, because repeating is set up again "
                            "on a new campaign"
                        ),
                    )
                ),
            ),
        ),
        ends=kept("a mailing keeps what was sent and the consent behind it"),
        never_from_file=(
            "Built on its page, where the audience is shown before it is approved. "
            "Nobody has a file of campaigns."
        ),
    ),
    forms=True,
    name=text("Name", 200, uses=Use.LIST | Use.SEARCH | Use.CREATE | Use.CHANGE),
    code=text("Code", 80, uses=Use.LIST | Use.SEARCH | Use.CREATE),
    marketing_campaign_id=link(
        "marketing_campaign",
        "Campaign",
        uses=Use.LIST | Use.FILTER | Use.CREATE | Use.CHANGE,
    ),
    status=choice("Status", CampaignStatus, uses=Use.LIST | Use.FILTER),
    scheduled_at=moment("Send on", uses=Use.LIST | Use.SORT),
    failure_reason=text("Why it failed", 255, uses=Use.PAGE),
    repeat_every=choice(
        "Repeat every", _Repeat, uses=Use.LIST | Use.CREATE | Use.CHANGE
    ),
    repeat_until=day("Repeat until", uses=Use.CREATE | Use.CHANGE),
    next_run_at=moment("Next time", uses=Use.LIST),
    link_page=text("Page the link opens", 60, uses=Use.PAGE),
    date_code=text("On each person's", 60, uses=Use.PAGE),
    date_days_after=whole("Days after it", uses=Use.PAGE),
    date_years=text("Only these years", 80, uses=Use.PAGE),
    date_daily_limit=whole("At most a day", uses=Use.PAGE),
)


def _asked(name: str, label: str, how: str = "text", **more: Any) -> ActionField:
    return ActionField(name, T(f"campaigns.ask.{name}", label), how, **more)


#: The choices and the left-out a form asks for; who answers each is offered to
#: ``dotmac_party.dates``. One nobody offers shows nothing and keeps nobody.
_AMONG: Final = (
    ("kind", "Only this kind of customer"),
    ("status", "Only customers in this status"),
    ("plan", "Only those on this plan"),
    ("reseller", "A reseller's customers, or not"),
)
_ALSO: Final = (
    ("ended", "Also ended customers"),
    ("died", "Also people marked as died"),
    ("complaint", "Also with an open ticket"),
    ("cut_off", "Also with a service cut off"),
)


def _channel_options(ctx: ListContext) -> list[tuple[str, str]]:
    """The connections that are set up, by their own names; never a typed list.
    Where the app has nothing that sets connections up: the two channels."""
    if not channels.connections_known():
        return [("email", "E-mail"), ("whatsapp", "WhatsApp")]
    found = {
        c.id: c
        for purpose in ("marketing", "service")
        for c in channels.offered(ctx.db, ctx.tenant_id, purpose)
        if c.channel.code in MESSAGES
    }
    return [(str(c.id), f"{c.name} ({c.channel.name})") for c in found.values()]


def _by_connection(
    ctx: ListContext, value: str, purpose: str
) -> tuple[str, UUID | None]:
    """(channel code, connection) of what was chosen. A connection that is off,
    gone or not for this purpose is refused."""
    if not channels.connections_known():
        return value, None
    try:
        picked = channels.chosen(ctx.db, ctx.tenant_id, [UUID(value)])[0]
    except ValueError:
        raise ActionRefused(_WRONG) from None
    if (
        not picked.on
        or not picked.messages
        or picked.channel.code not in MESSAGES
        or not channels.usable(picked.channel, purpose)
    ):
        raise ActionRefused(_CHANNEL)
    return picked.channel.code, picked.id


def _set_link_page(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """While nothing is going out. What was approved named the page, so with
    approval on a change waits for approval again."""
    row = ctx.db.get(Campaign, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_THERE)
    if row.status not in ("draft", "paused"):
        raise ActionRefused(_NOT_NOW)
    chosen = str(values.get("link_to") or "") or None
    if chosen == row.link_page:
        return
    row.link_page = chosen
    if approval.approval_on(ctx.db, ctx.tenant_id):
        for step in ctx.db.scalars(
            select(CampaignStep).where(
                CampaignStep.tenant_id == ctx.tenant_id,
                CampaignStep.campaign_id == row.id,
                CampaignStep.approved_words.is_not(None),
            )
        ):
            step.approved_words = ""


def _link_pages(ctx: ListContext) -> list[tuple[str, str]]:
    return mailing_link.pages(ctx.db, ctx.tenant_id)


def _date_options(ctx: ListContext) -> list[tuple[str, str]]:
    return [(code, held.label) for code, held in sorted(dates.DATES.items())]


def _narrow_options(code: str) -> Callable[[ListContext], list[tuple[str, str]]]:
    def options(ctx: ListContext) -> list[tuple[str, str]]:
        found = dates.NARROWS.get(code)
        return list(found.options(ctx.db, ctx.tenant_id)) if found else []

    return options


def _date_of(ctx: ListContext, values: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a campaign on people's dates keeps, or None for any other."""
    code = str(values.get("date_of") or "")
    if not code:
        if values.get("repeat_every") == "date":
            raise ActionRefused(_DATE)
        return None
    held = dates.DATES.get(code)
    years = str(values.get("years") or "").strip()
    if held is None or values.get("purpose") == "service":
        raise ActionRefused(_DATE)
    # choosing by years of a private date would tell who is how old
    if years and (held.private or not held.yearly):
        raise ActionRefused(_DATE)
    try:
        dated.years_of(years)
    except ValueError:
        raise ActionRefused(_DATE) from None
    limit = values.get("daily_limit")
    return {
        "date_code": code,
        "date_days_after": int(values.get("days_after") or 0),
        "date_years": years or None,
        "date_narrow": {
            key: str(values[f"among_{key}"])
            for key, _ in _AMONG
            if values.get(f"among_{key}")
        },
        "date_also": [
            key
            for key, _ in _ALSO
            if str(values.get(f"also_{key}") or "").lower() in ("true", "on", "1")
        ],
        "date_daily_limit": int(limit) if limit else None,
    }


_ASK: Final = (
    _asked(
        "purpose",
        "Kind",
        "select",
        required=True,
        options=(
            ("marketing", T("campaigns.purpose.marketing", "Marketing")),
            ("service", T("campaigns.purpose.service", "Service message")),
        ),
    ),
    _asked(
        "message_channel",
        "Channel",
        "select",
        required=True,
        options=_channel_options,
    ),
    _asked("template", "Template"),
    _asked(
        "link_to",
        "Page the link opens ({link} in the text)",
        "select",
        options=_link_pages,
    ),
    _asked("send_day", "Send on", "date"),
    _asked("send_clock", "At (HH:MM)"),
    _asked("zone", "Time zone"),
    _asked("window_from", "Only between (HH:MM)"),
    _asked("window_to", "And (HH:MM)"),
    _asked("date_of", "On each person's", "select", options=_date_options),
    _asked("days_after", "Days after it (before: less than 0)", "number"),
    _asked("years", "Only these years (as 1, 5, 10)"),
    *(
        _asked(f"among_{code}", label, "select", options=_narrow_options(code))
        for code, label in _AMONG
    ),
    *(_asked(f"also_{code}", label, "checkbox") for code, label in _ALSO),
    _asked("daily_limit", "At most a day", "number", min_value=1),
)


def _clock(value: str) -> time | None:
    if not value.strip():
        return None
    try:
        return time.fromisoformat(value.strip())
    except ValueError:
        raise ActionRefused(_WRONG) from None


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    said = {k: str(values.get(k) or "").strip() for k in ("template", "zone")}
    start = _clock(str(values.get("window_from") or ""))
    end = _clock(str(values.get("window_to") or ""))
    dated_on = _date_of(ctx, values)
    send_day = values.get("send_day")
    if dated_on is not None:
        here = company_zone(ctx.db, ctx.tenant_id)
        said["zone"] = said["zone"] or str(here)
        send_day = send_day or ctx.now.astimezone(here).date()
    scheduled_at = None
    if send_day is not None:
        try:
            zone = ZoneInfo(said["zone"] or "UTC")
        except (ZoneInfoNotFoundError, ValueError):
            raise ActionRefused(_WRONG) from None
        clock = _clock(str(values.get("send_clock") or "")) or time(9)
        scheduled_at = datetime.combine(send_day, clock, tzinfo=zone)
    now = datetime.now(UTC)

    def kept(spec: Any) -> timedelta:
        return timedelta(days=resolve(ctx.db, spec, tenant_id=ctx.tenant_id))

    is_service = values.get("purpose") == "service"
    channel, connection_id = _by_connection(
        ctx, str(values["message_channel"]), "service" if is_service else "marketing"
    )
    if is_service:
        if not ctx.can(RIGHT_SERVICE):
            raise ActionRefused(NOT_SERVICE)
        marketing = {message.code for message in MESSAGES.values()}
        written_for = None
        if said["template"]:
            try:
                written_for = templates.get_by_slug(
                    ctx.db, ctx.tenant_id, said["template"], channel
                ).context
            except NotFoundError:
                raise ActionRefused(_WRONG) from None
        if written_for in marketing:
            raise ActionRefused(_MARKETING_TEXT)
    try:
        made = service.create_campaign(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=CreateCampaign(
                code=str(values["code"]),
                name=str(values["name"]),
                kind=CampaignKind.SERVICE if is_service else CampaignKind.ONE_TIME,
                channel=channel,
                timezone=said["zone"] or None,
                scheduled_at=scheduled_at,
                send_window_start=start,
                send_window_end=end,
                sender_key="default",
                steps=(
                    SequenceStep(0, timedelta(0), said["template"] or None, channel),
                ),
                evidence_expires_at=now + kept(EVIDENCE_DAYS),
                pii_expires_at=now + kept(ADDRESS_DAYS),
            ),
            idempotency_key=f"page:{record_id}",
            idempotency_expires_at=now + timedelta(days=1),
            recorded_at=now,
        )
    except (ContractError, service.CampaignError):
        raise ActionRefused(_WRONG) from None
    made.repeat_every = values.get("repeat_every") or None
    made.repeat_until = values.get("repeat_until")
    made.connection_id = connection_id
    made.marketing_campaign_id = _part_of(ctx, values)
    made.link_page = str(values.get("link_to") or "") or None
    if dated_on is not None:
        made.repeat_every = "date"
        made.date_code = dated_on["date_code"]
        made.date_days_after = dated_on["date_days_after"]
        made.date_years = dated_on["date_years"]
        made.date_narrow = dated_on["date_narrow"]
        made.date_also = dated_on["date_also"]
        made.date_daily_limit = dated_on["date_daily_limit"]
    return made.id


def _part_of(ctx: ListContext, values: Mapping[str, Any]) -> Any:
    """The campaign a mailing is hung under, for who may see that campaign."""
    chosen = values.get("marketing_campaign_id")
    if chosen is not None and not ctx.can(MARKETING_READ):
        raise ActionRefused(_NOT_NOW)
    return chosen


def _change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(Campaign, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or row.status != "draft":
        raise ActionRefused(_NOT_NOW)
    row.name = str(values.get("name") or row.name)
    if "marketing_campaign_id" in values:
        row.marketing_campaign_id = _part_of(ctx, values)
    if "repeat_every" in values:
        row.repeat_every = values["repeat_every"] or None
    if "repeat_until" in values:
        row.repeat_until = values["repeat_until"]


def _people(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Who gets it: the people chosen, or, before choosing, who would be. Names
    only; consent is asked again when each message leaves."""
    row = ctx.db.get(Campaign, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    if row.date_code:
        return _preview(ctx, row) if offset == 0 else []
    source = ctx.db.get(Campaign, row.repeated_from) if row.repeated_from else None
    held = dates.DATES.get((source.date_code if source else None) or "")
    if held is not None and held.private:
        # names beside the day they were written to would tell the date
        many = ctx.db.scalar(
            select(func.count())
            .select_from(CampaignRecipient)
            .where(
                CampaignRecipient.tenant_id == ctx.tenant_id,
                CampaignRecipient.campaign_id == row.id,
            )
        )
        return [_line("total", row, f"{many} people", "chosen")] if offset == 0 else []
    chosen = ctx.db.scalars(
        select(CampaignRecipient.source_subject_id)
        .where(
            CampaignRecipient.tenant_id == ctx.tenant_id,
            CampaignRecipient.campaign_id == row.id,
        )
        .order_by(CampaignRecipient.id)
    ).all()
    badge = "chosen"
    left: list[Entry] = []
    if chosen:
        ids = [UUID(value) for value in chosen]
    else:
        channel = ctx.db.scalar(
            select(CampaignRevision.channel)
            .where(
                CampaignRevision.tenant_id == ctx.tenant_id,
                CampaignRevision.campaign_id == row.id,
            )
            .order_by(CampaignRevision.revision_number.desc())
            .limit(1)
        )
        held = service._revision(ctx.db, ctx.tenant_id, row)
        found = []
        if channel and held.kind != CampaignKind.SERVICE.value:
            # who is on the stop list is not chosen either
            found = [
                (person, address)
                for person, address in agreed_addresses(ctx.db, ctx.tenant_id, channel)
                if not suppression_reason(
                    ctx.db,
                    ctx.tenant_id,
                    channel=channel,
                    address=address,
                    category="marketing",
                )
            ]
            if offset == 0:
                left = _left_out(ctx, row, channel, [address for _, address in found])
        ids, badge = [person for person, _ in found], "would get it"
    page = ids[offset : offset + limit]
    names = dict(
        ctx.db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id, Party.id.in_(page)
            )
        ).all()
    )
    head = (
        [
            Entry(
                id="total",
                when=row.created_at,
                who="",
                text=f"{len(ids)} people",
                badge=badge,
            )
        ]
        if offset == 0
        else []
    )
    return (
        head
        + left
        + [
            Entry(id=str(one), when=row.created_at, who="", text=names.get(one, ""))
            for one in page
        ]
    )


def _left_out(
    ctx: ListContext, row: Any, channel: str, reached: list[str]
) -> list[Entry]:
    """Numbers and why, never a name."""
    counted = left_out_of_offers(ctx.db, ctx.tenant_id, channel, reached)
    known = channels.channel(channel)
    lacking = "no number" if known.address == channels.PHONE else "no address"
    return [
        _line(code, row, f"{many} people: {why}", "left out")
        for code, many, why in (
            ("no_yes", counted.no_yes, f"no yes for {known.name}"),
            ("stopped", counted.stopped, "stopped"),
            ("no_address", counted.no_address, lacking),
        )
        if many
    ]


def _before_sending(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """The finished link, or what is to be said about it. No stop by itself."""
    row = ctx.db.get(Campaign, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id or offset:
        return []
    said = mailing_link.remark(ctx.db, row)
    out = [_line("link", row, said)] if said else []
    held = series.messages(ctx.db, row)
    if len(held) > 1:
        # with approval off, this is where whoever sends sees what follows what
        out += [
            _line(
                f"message{number}",
                row,
                f"Message {number}: {slug}"
                + (f", {days} days after the one before" if number > 1 else ""),
            )
            for number, slug, days in held
        ]
    return out


def _line(code: str, row: Any, said: str, badge: str = "") -> Entry:
    return Entry(id=code, when=row.created_at, who="", text=said, badge=badge)


def _preview(ctx: ListContext, row: Any) -> list[Entry]:
    """Numbers and the text as anybody would get it; never a name."""
    revision = service._revision(ctx.db, ctx.tenant_id, row)
    today = ctx.now.astimezone(company_zone(ctx.db, ctx.tenant_id)).date()
    out = []
    for days in (7, 30):
        many = dated.upcoming(ctx.db, row, revision.channel, today, days)
        out.append(
            _line(
                f"days{days}",
                row,
                f"{many} people in the next {days} days",
                "would get it",
            )
        )
    step = ctx.db.scalar(
        select(CampaignStep.template_slug)
        .where(
            CampaignStep.tenant_id == ctx.tenant_id,
            CampaignStep.revision_id == revision.id,
        )
        .order_by(CampaignStep.position)
        .limit(1)
    )
    if step:
        try:
            link = mailing_link.link_of(ctx.db, row)
            _, body = templates.render_published(
                ctx.db,
                ctx.tenant_id,
                step,
                revision.channel,
                {"link": link} if link else {},
            )
        except NotFoundError:
            body = ""
        if body:
            out.append(_line("example", row, body, "example"))
    return out


def _stop_one(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Nothing more of this campaign goes to the person at this address."""
    row = ctx.db.get(Campaign, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_NOW)
    given = str(values.get("address") or "").strip().lower()
    found = ctx.db.scalars(
        select(CampaignRecipient.id).where(
            CampaignRecipient.tenant_id == ctx.tenant_id,
            CampaignRecipient.campaign_id == record_id,
            func.lower(CampaignRecipient.address) == given,
        )
    ).all()
    if not found:
        raise ActionRefused(_NOT_THERE)
    for index, recipient_id in enumerate(found):
        service.stop_recipient(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=StopRecipient(
                recipient_id,
                RecipientStopReason.STAFF,
                "campaigns.page",
                f"{ctx.key}:{index}",
                datetime.now(UTC),
            ),
        )


def _choose_unanswered(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(Campaign, record_id)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.status != CampaignStatus.DRAFT
        or row.repeat_every == "date"
    ):
        raise ActionRefused(_NOT_NOW)
    revision = service._revision(ctx.db, ctx.tenant_id, row)
    # as "everyone who said yes": never a service message
    if revision.kind == CampaignKind.SERVICE.value:
        raise ActionRefused(_NOBODY_CHOSEN)
    people = unanswered.agreed(
        ctx.db,
        ctx.tenant_id,
        revision.channel,
        str(values.get("earlier") or ""),
    )
    if people is None or record_id == people.earlier:
        raise ActionRefused(_NOT_THERE)
    if not take_agreed(
        ctx.db,
        ctx.tenant_id,
        record_id,
        revision.channel,
        people.addresses,
        datetime.now(UTC),
    ):
        raise ActionRefused(_NOBODY_LEFT)


_SENT_STATES: Final = ("accepted", "delivered")
_NOT_SENT: Final = ("failed", "rejected", "bounced", "suppressed")


def _messages(wanted: str) -> Callable[..., dict[Any, str]]:
    """How many of a mailing's messages are sent, not sent, unknown or waiting.
    A follow-up never due, because the one before it failed, is none of these."""
    step = CampaignRecipientStep
    condition = {
        "sent": step.delivery_state.in_(_SENT_STATES),
        "not_sent": step.delivery_state.in_(_NOT_SENT) | (step.status == "cancelled"),
        "unknown": step.delivery_state == "unknown",
        "waiting": step.status.in_(("scheduled", "deferred", "intent_published"))
        & (step.delivery_state != "unknown"),
    }[wanted]

    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        found = dict(
            db.execute(
                select(step.campaign_id, func.count())
                .where(
                    step.tenant_id == scope.tenant_id,
                    step.campaign_id.in_(ids),
                    condition,
                )
                .group_by(step.campaign_id)
            ).all()
        )
        return {key: str(found.get(key, 0)) for key in ids}

    return read


_MESSAGE_COUNTS: Final = tuple(
    computed(f"messages_{name}", label, _messages(name))
    for name, label in (
        ("sent", "Sent"),
        ("not_sent", "Not sent"),
        ("unknown", "Unknown"),
        ("waiting", "Waiting"),
    )
)

CAMPAIGN: Final = resource(
    cast(Any, Campaign),
    asks_rights=rights_where_installed("campaigns.campaign.service", "customers.read"),
    computed=_MESSAGE_COUNTS,
    create=_make,
    change=_change,
    ask=_ASK,
    filter_words=(
        FilterSpec(
            "marketing_campaign_id",
            T("campaigns.filter.campaign", "Campaign"),
            common=False,
            record="marketing_campaign",
        ),
    ),
    actions=(
        record_action(
            "set_link_page",
            T("campaigns.set_link_page", "Choose the link's page"),
            "campaigns.campaign.change",
            _set_link_page,
            ask=(
                ActionField(
                    "link_to",
                    T(
                        "campaigns.ask.link_to",
                        "Page the link opens ({link} in the text)",
                    ),
                    "select",
                    options=_link_pages,
                ),
            ),
            applies_to=lambda row: str(row.get("status")) in ("draft", "paused"),
            refusals=(_NOT_NOW, _NOT_THERE),
        ),
        record_action(
            "add_later_message",
            T("campaigns.add_later_message", "Add a later message"),
            "campaigns.campaign.change",
            series.add_later_message,
            ask=(
                _asked("template", "Template", required=True),
                _asked(
                    "days",
                    "Days after the one before",
                    "number",
                    required=True,
                    min_value=1,
                    max_value=365,
                ),
            ),
            applies_to=lambda row: str(row.get("status")) == "draft",
            refusals=series.REFUSALS,
        ),
        *(
            (
                record_action(
                    "choose_unanswered",
                    T("campaigns.choose_unanswered", "Choose who didn't answer")
                    if taken_in(ObservationKind.REPLY)
                    else T("campaigns.choose_unread", "Choose who didn't read"),
                    "campaigns.campaign.choose",
                    _choose_unanswered,
                    ask=(
                        _asked(
                            "earlier",
                            "Of which mailing",
                            "select",
                            required=True,
                            options=unanswered.options,
                        ),
                    ),
                    refusals=(_NOT_NOW, _NOT_THERE, _NOBODY_CHOSEN, _NOBODY_LEFT),
                ),
            )
            if CHOOSES_QUIET
            else ()
        ),
        record_action(
            "stop_one",
            T("campaigns.stop_one", "Stop one person"),
            "campaigns.campaign.change",
            _stop_one,
            ask=(_asked("address", "Their address", required=True),),
            confirm=T("campaigns.stop_one.effect", "Nothing more is sent to them."),
            refusals=(_NOT_NOW, _NOT_THERE),
        ),
    ),
    refusals=(
        *approval.ASK_REFUSALS,
        _NOT_NOW,
        _CHANNEL,
        _WRONG,
        _NOBODY,
        _NOBODY_CHOSEN,
        NOT_SERVICE,
        NO_REPEAT,
        _MARKETING_TEXT,
        *mailing_link.REFUSALS,
        NOT_YOURS,
        _DATE,
        *series.REFUSALS,
    ),
    sections=(
        EntriesSection(
            "people",
            T("campaigns.people", "Who gets it"),
            _people,
            read="campaigns.campaign.read",
        ),
        EntriesSection(
            "before_sending",
            T("campaigns.before_sending", "Before sending"),
            _before_sending,
            read="campaigns.campaign.read",
        ),
    ),
)


def _choose(ctx: ListContext, record_id: UUID, reason: str) -> None:
    """Everyone who said yes to marketing on the campaign's channel."""
    held = ctx.db.get(Campaign, record_id)
    if held is not None and held.repeat_every == "date":
        raise ActionRefused(_NOT_NOW)
    revision = ctx.db.scalar(
        select(CampaignRevision)
        .where(
            CampaignRevision.tenant_id == ctx.tenant_id,
            CampaignRevision.campaign_id == record_id,
        )
        .order_by(CampaignRevision.revision_number.desc())
        .limit(1)
    )
    if revision is None:
        raise ActionRefused(_NOT_NOW)
    # a service message goes to people somebody chose, never to "everyone who
    # said yes to marketing"
    if revision.kind == CampaignKind.SERVICE.value:
        raise ActionRefused(_NOBODY_CHOSEN)
    if not take_agreed(
        ctx.db,
        ctx.tenant_id,
        record_id,
        revision.channel,
        None,
        datetime.now(UTC),
    ):
        raise ActionRefused(_NOBODY)


def _keep_sender(ctx: ListContext, record_id: UUID) -> None:
    row = ctx.db.get(Campaign, record_id)
    if row is not None and row.tenant_id == ctx.tenant_id:
        row.sent_by_party_id = ctx.actor.id
        ctx.db.flush()


def _ask_approval(ctx: ListContext, record_id: UUID, reason: str) -> None:
    approval.ask(ctx, record_id, {})


def _plan(ctx: ListContext, record_id: UUID, reason: str) -> None:
    still_theirs(ctx, record_id)
    held = ctx.db.get(Campaign, record_id)
    if held is not None and (said := approval.clear(ctx.db, held, ctx.actor.id)):
        raise ActionRefused(said)
    if held is not None and (why := mailing_link.missing(ctx.db, held)):
        raise ActionRefused(why)
    if held is not None and (more := series.check(ctx.db, held, datetime.now(UTC))):
        raise ActionRefused(more)
    _keep_sender(ctx, record_id)
    now = datetime.now(UTC)
    if held is not None and held.repeat_every == "date":
        if (held.date_code or "") not in dates.DATES:
            raise ActionRefused(_DATE)
        service.schedule_dated(
            ctx.db, tenant_id=ctx.tenant_id, campaign_id=record_id, recorded_at=now
        )
    else:
        service.schedule_campaign(
            ctx.db,
            tenant_id=ctx.tenant_id,
            campaign_id=record_id,
            timers=Timers(),
            idempotency_key=f"page:plan:{record_id}",
            idempotency_expires_at=now + timedelta(days=1),
            recorded_at=now,
        )
    row = ctx.db.get(Campaign, record_id)
    if row is not None:
        arm(ctx.db, row)


def _stop_repeating(ctx: ListContext, record_id: UUID, reason: str) -> None:
    row = ctx.db.get(Campaign, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or row.next_run_at is None:
        raise ActionRefused(_NOT_NOW)
    row.next_run_at = None


def _send_now(ctx: ListContext, record_id: UUID, reason: str) -> None:
    row = ctx.db.get(Campaign, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or row.status != "draft":
        raise ActionRefused(_NOT_NOW)
    if row.repeat_every == "date":
        raise ActionRefused(_NOT_NOW)
    row.scheduled_at = datetime.now(UTC)
    ctx.db.flush()
    _plan(ctx, record_id, reason)


def _pause(ctx: ListContext, record_id: UUID, reason: str) -> None:
    service.pause_campaign(
        ctx.db,
        tenant_id=ctx.tenant_id,
        campaign_id=record_id,
        paused_at=datetime.now(UTC),
    )


def _resume(ctx: ListContext, record_id: UUID, reason: str) -> None:
    """Both "Resume" and "Back to plan": the engine goes where it had been."""
    still_theirs(ctx, record_id)
    held = ctx.db.get(Campaign, record_id)
    if held is not None and not approval.words_stand(ctx.db, held):
        if said := approval.clear(ctx.db, held, ctx.actor.id):
            raise ActionRefused(said)
    if held is not None and (why := mailing_link.missing(ctx.db, held)):
        raise ActionRefused(why)
    # planned and not yet started: planned again, so asked as at "Plan"
    if (
        held is not None
        and held.started_at is None
        and (more := series.check(ctx.db, held, datetime.now(UTC)))
    ):
        raise ActionRefused(more)
    _keep_sender(ctx, record_id)
    service.resume_campaign(
        ctx.db,
        tenant_id=ctx.tenant_id,
        campaign_id=record_id,
        timers=Timers(),
        resumed_at=datetime.now(UTC),
    )
    # what was given up goes only by its own button, once the mailing has
    # finished; with nothing left to send, the sending job finishes it


def _leave_unknown(ctx: ListContext, record_id: UUID, reason: str) -> None:
    left = service.leave_unknown(
        ctx.db,
        tenant_id=ctx.tenant_id,
        campaign_id=record_id,
        timers=Timers(),
        at=datetime.now(UTC),
    )
    if not left:
        raise ActionRefused(_NOT_NOW)


def _resume_without(ctx: ListContext, record_id: UUID, reason: str) -> None:
    """What fell due while it waited is not sent; the rest goes on."""
    still_theirs(ctx, record_id)
    service.drop_waiting(
        ctx.db,
        tenant_id=ctx.tenant_id,
        campaign_id=record_id,
        timers=Timers(),
        dropped_at=datetime.now(UTC),
    )
    _resume(ctx, record_id, reason)


def _cancel(ctx: ListContext, record_id: UUID, reason: str) -> None:
    service.cancel_campaign(
        ctx.db,
        tenant_id=ctx.tenant_id,
        campaign_id=record_id,
        timers=Timers(),
        reason=reason,
        cancelled_at=datetime.now(UTC),
    )


def _fits(code: str, started_at: datetime | None) -> bool:
    """ "Resume" is for one that had started, "Back to plan" for one that had not."""
    if code in ("resume", "resume_without"):
        return started_at is not None
    return code != "back_to_plan" or started_at is None


def _carried(code: str, do: Callable[[ListContext, UUID, str], None]) -> None:
    asked = {
        "back_to_plan": "resume",
        "resume_without": "resume",
        "ask_approval": "change",
        "leave_unknown": "resume",
    }.get(code, code)
    right = f"campaigns.campaign.{asked}"

    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Any,
        reason: str = "",
        day: Any = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        before = ctx.db.get(Campaign, record_id)
        if not ctx.can(right) or before is None or not _fits(code, before.started_at):
            raise ActionRefused(_NOT_NOW)
        try:
            do(ctx, record_id, reason)
        except (ContractError, service.CampaignError):
            raise ActionRefused(_NOT_NOW) from None
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=str(ctx.actor.id),
            action=f"campaigns.campaign.{code}",
            entity_type="campaign",
            entity_id=str(record_id),
            details={"reason": reason} if reason else {},
        )
        row = ctx.db.get(Campaign, record_id)
        state = str(getattr(row.status, "value", row.status)) if row else ""
        return Answer(DONE, record_id, ctx.actor_id, datetime.now(UTC), state)

    def why_not(
        ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
    ) -> str | None:
        row = ctx.db.get(Campaign, record_id)
        if said := plain():
            return said
        if code == "ask_approval":
            on = approval.approval_on(ctx.db, ctx.tenant_id)
            return None if on else str(approval.NOT_ON)
        return None if row and _fits(code, row.started_at) else str(_NOT_NOW)

    record_actions.carried_by(
        Campaign,
        code,
        run,
        why_not=why_not
        if code in ("resume", "resume_without", "back_to_plan", "ask_approval")
        else None,
        moves_value=False,
        inside=code in _MOVES,
    )


ACTIONS: Final = (
    ("choose", _choose),
    ("ask_approval", _ask_approval),
    ("plan", _plan),
    ("send_now", _send_now),
    ("pause", _pause),
    ("resume", _resume),
    ("resume_without", _resume_without),
    ("back_to_plan", _resume),
    ("cancel", _cancel),
    ("leave_unknown", _leave_unknown),
    ("stop_repeating", _stop_repeating),
)


def _never_left(
    locked: Locked, campaign: Campaign, value: Act, now: datetime
) -> list[Any]:
    """The kernel moves the status; this resends what surely never left."""
    db = object_session(campaign)
    assert db is not None
    revision = service._revision(db, campaign.tenant_id, campaign)
    ends = revision.delivery_expires_at
    if ends is not None and now >= service._as_utc(ends):
        raise ConflictError(str(_TOO_LATE), code="blocked")
    campaign.retried_at, campaign.completed_at = now, None
    actor = UUID(locked.actor_id)
    if not send_unsent_again(db, campaign.tenant_id, campaign.id, actor, now):
        raise ConflictError(str(_NONE_UNSENT), code="blocked")
    campaign.sent_by_party_id = actor
    return []


def wire(module: ModuleManifest) -> None:
    actions_of(Campaign, module=module, steps={"try_unsent": Step(rule=_never_left)})
    for code, do in ACTIONS:
        _carried(code, do)
