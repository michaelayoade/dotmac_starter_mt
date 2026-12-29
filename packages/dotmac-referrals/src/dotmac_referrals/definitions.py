"""Referrals as a definition: the list, the record page and the API.

A referral is made by a code at first contact, never by a form; source and notes
are typed afterwards. Qualify, reject and give the reward are the module's
commands.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel import record_actions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    choice,
    currency,
    existing,
    kept,
    kind,
    lets_go,
    link,
    moment,
    none,
    quantity,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.retiring import retiring
from dotmac_kernel.suggestions import Suggestion, suggested
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_referrals import reward, service
from dotmac_referrals.contracts import (
    CaptureReferral,
    ContractError,
    CreateProgramme,
    IssueCode,
    RecordConversion,
    fingerprint,
)
from dotmac_referrals.models import (
    Referral,
    ReferralCode,
    ReferralProgramme,
    ReferralStatus,
    RewardState,
)

__all__ = ["CODE", "PROGRAMME", "REFERRAL", "capture_by_code", "code_good", "wire"]

_GONE: Final = T("referrals.gone", "This record was not found")
_PROGRAMME: Final = T(
    "referrals.programme.refused", "A programme has a name and a code of its own"
)
_CODE_NEEDS: Final = T(
    "referrals.code.refused",
    "A code has a programme, a holder, its own letters and a day still to come",
)
_NOT_NOW: Final = T("referrals.not_now", "This is not possible now")


def _credit_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    return [
        Suggestion(reference, label)
        for reference, label in reward.accounts_to_credit(ctx, record_id)
    ]


def _step(code: str, label: str, start: tuple[str, ...], to: str, **more: Any) -> Any:
    right = f"referrals.referral.{code}"
    return action(code, label, right=right, from_states=start, to=to, **more)


existing(
    Referral,
    kind(
        "referral",
        "Referral",
        read="referrals.referral.read",
        change="referrals.referral.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="referred_subject_ref",
        lifecycle=steps(
            "status",
            start="waiting",
            actions=(
                _step(
                    "qualify",
                    "Qualify",
                    ("waiting", "expired"),
                    "qualified",
                    undone_by=(
                        "can't be undone, because a qualified referral does not "
                        "go back; reject ends it"
                    ),
                ),
                lets_go(
                    _step(
                        "reject",
                        "Reject",
                        ("waiting", "qualified", "expired"),
                        "rejected",
                        reason=True,
                        undone_by=(
                            "can't be undone, because a rejected "
                            "referral stays rejected"
                        ),
                    )
                ),
                _step(
                    "reward",
                    "Give reward",
                    ("qualified",),
                    "rewarded",
                    ask={
                        "credit_account": suggested(
                            "Account to credit", of=_credit_choices
                        )
                    },
                    optional=("credit_account",),
                    undone_by="take_back",
                ),
                _step(
                    "take_back",
                    "Take reward back",
                    ("rewarded",),
                    "qualified",
                    reason=True,
                    undone_by=(
                        "can't be undone, because a reward taken back is not given "
                        "again; goodwill is given by hand if it is owed"
                    ),
                ),
            ),
        ),
        ends=kept("A referral is rejected or taken back; it stays."),
    ),
    forms=True,
    referred_subject_ref=text("New person", 255, uses=Use.LIST | Use.SEARCH),
    status=choice("Status", ReferralStatus, uses=Use.LIST | Use.FILTER),
    attributed_at=moment("Made on", uses=Use.LIST | Use.SORT),
    source=text("Source", 80, uses=Use.LIST | Use.FILTER | Use.CHANGE),
    notes=text("Notes", uses=Use.CHANGE),
    qualified_at=moment("Qualified on", uses=Use.LIST),
    reject_reason=text("Reason", 500, uses=Use.PAGE),
    reward_state=choice("Reward state", RewardState, uses=Use.LIST | Use.FILTER),
    reward_amount=quantity("Reward", uses=Use.LIST),
    reward_currency=currency("Currency", uses=Use.LIST),
)


def _party_names(ctx: ListContext, refs: Mapping[Any, str]) -> dict[Any, str]:
    """``{row: party reference}`` to ``{row: name}``; a reference that is no
    party here stays as it is."""
    ids = {}
    for row, ref in refs.items():
        try:
            ids[row] = UUID(str(ref))
        except ValueError:
            continue
    names = dict(
        ctx.db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id, Party.id.in_(ids.values())
            )
        ).all()
    )
    return {row: names.get(ids.get(row), ref) for row, ref in refs.items()}


def _new_person(ctx: ListContext, rows: Any) -> dict[Any, str]:
    return _party_names(ctx, {row.id: row.referred_subject_ref for row in rows})


def _brought_by(ctx: ListContext, rows: Any) -> dict[Any, str]:
    held = dict(
        ctx.db.execute(
            select(Referral.id, ReferralCode.referrer_ref)
            .join(ReferralCode, ReferralCode.id == Referral.code_id)
            .where(
                Referral.tenant_id == ctx.tenant_id,
                Referral.id.in_([row.id for row in rows]),
            )
        ).all()
    )
    return _party_names(ctx, held)


REFERRAL: Final = resource(
    cast(Any, Referral),
    # the accounts to choose from are named only to who reads billing accounts
    asks_rights=rights_where_installed("billing.account.read"),
    computed=(
        computed("new_person_name", "New person's name", _new_person),
        computed("brought_by", "Brought by", _brought_by),
    ),
    refusals=reward.WORDS,
    actions=(
        record_action(
            "approve_reward",
            T("referrals.reward.approve", "Approve reward"),
            "referrals.referral.reward",
            reward.approve,
            applies_to=lambda record: str(record.get("reward_state")) == "waiting",
            confirm=T("referrals.reward.approve_confirm", "Approve this reward?"),
            refusals=reward.WORDS,
        ),
    ),
)

existing(
    ReferralProgramme,
    kind(
        "referral_programme",
        "Referral programme",
        read="referrals.programme.read",
        change="referrals.programme.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        lifecycle=none("in use once set up"),
        ends=kept("Referrals and rewards point to it."),
    ),
    forms=True,
    code=text("Code", 80, uses=Use.LIST | Use.SEARCH | Use.CREATE),
    name=text("Name", 200, uses=Use.LIST | Use.SEARCH | Use.CREATE),
    status=text("Status", 24, uses=Use.LIST | Use.FILTER),
)

existing(
    ReferralCode,
    kind(
        "referral_code",
        "Referral code",
        read="referrals.code.read",
        change="referrals.code.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        lifecycle=none("good until its day"),
        ends=kept("Ends by being stopped or by its day; it stays."),
        never_from_file="A code decides who is rewarded: made on the person's page.",
    ),
    forms=True,
    programme_id=link("referral_programme", "Programme", uses=Use.LIST | Use.CREATE),
    code=text("Code", 80, uses=Use.LIST | Use.SEARCH | Use.CREATE),
    status=text("Status", 24, uses=Use.LIST | Use.FILTER),
    expires_at=moment("Good until", uses=Use.LIST | Use.CREATE),
)


def _make_programme(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    # nothing is rewarded by itself: a person confirms, and no money moves here
    try:
        made = service.create_programme(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateProgramme(
                str(values.get("code") or ""),
                str(values.get("name") or ""),
                "staff-confirms",
                "none",
            ),
            recorded_at=ctx.now,
        )
    except (service.ReferralError, ContractError, ValueError):
        raise ActionRefused(_PROGRAMME) from None
    return made.id


def _make_code(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    programme, referrer = values.get("programme_id"), values.get("referrer")
    until = values.get("expires_at")
    if not (programme and referrer and until):
        raise ActionRefused(_CODE_NEEDS)
    try:
        made = service.issue_code(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=IssueCode(
                UUID(str(programme)),
                str(referrer),
                str(values.get("code") or ""),
                until,
            ),
            recorded_at=ctx.now,
        )
    except (service.ReferralError, ContractError, ValueError):
        raise ActionRefused(_CODE_NEEDS) from None
    return made.id


def _holders(ctx: ListContext, rows: Any) -> dict[Any, str]:
    return _party_names(ctx, {row.id: row.referrer_ref for row in rows})


PROGRAMME: Final = resource(
    cast(Any, ReferralProgramme),
    create=_make_programme,
    changes=False,
    refusals=(_PROGRAMME,),
)
CODE: Final = resource(
    cast(Any, ReferralCode),
    # the box "Whose code" reads persons
    asks_rights=rights_where_installed("party.party.read", "party.see_all"),
    create=_make_code,
    changes=False,
    actions=retiring(ReferralCode, "status", gone="revoked"),
    ask=(
        ActionField(
            "referrer",
            T("referrals.code.referrer", "Whose code"),
            kind="record",
            record="party",
            required=True,
        ),
    ),
    computed=(computed("holder", "Whose code", _holders),),
    refusals=(_CODE_NEEDS,),
)


def code_good(db: Session, tenant_id: UUID, code: str, at: datetime) -> bool:
    """Whether somebody could be referred by this code at that moment."""
    return (
        db.scalar(
            select(ReferralCode.id).where(
                ReferralCode.tenant_id == tenant_id,
                ReferralCode.code == code.strip().upper(),
                ReferralCode.status == "active",
                ReferralCode.expires_at > at,
            )
        )
        is not None
    )


def capture_by_code(
    db: Session, tenant_id: UUID, code: str, person_id: UUID, submission_id: UUID
) -> None:
    """A newcomer typed a code. Only their first referral stands, nobody brings
    themselves, and a code that is not good says nothing."""
    code, ref = code.strip().upper(), str(person_id)
    if not code:
        return
    scope = TenantScope(tenant_id)
    held = db.scalar(
        select(ReferralCode.referrer_ref).where(
            ReferralCode.tenant_id == tenant_id, ReferralCode.code == code
        )
    )
    if held is None or held == ref:
        return
    if db.scalar(
        select(Referral.id)
        .where(Referral.tenant_id == tenant_id, Referral.referred_subject_ref == ref)
        .limit(1)
    ):
        return
    try:
        service.capture_referral(
            db,
            scope=scope,
            command=CaptureReferral(
                code,
                ref,
                "sales.public_form",
                str(submission_id),
                fingerprint({"code": code, "person": ref}),
            ),
            recorded_at=datetime.now(UTC),
        )
    except service.NotFound:
        return


def _qualify(ctx: ListContext, record_id: UUID, reason: str) -> None:
    said = fingerprint({"referral": str(record_id), "by": str(ctx.actor.id)})
    service.record_conversion(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=RecordConversion(record_id, f"staff:{record_id}", said),
        recorded_at=datetime.now(UTC),
    )


def _reject(ctx: ListContext, record_id: UUID, reason: str) -> None:
    service.reject_referral(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        referral_id=record_id,
        reason=reason,
    )


def _carried(code: str, do: Callable[[ListContext, UUID, str], None] | None) -> None:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Any,
        reason: str = "",
        day: Any = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        if not ctx.can(f"referrals.referral.{code}"):
            raise ActionRefused(_NOT_NOW)
        row = ctx.db.get(Referral, record_id)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ActionRefused(_GONE)
        try:
            if code == "reward":
                chosen = str((values or {}).get("credit_account") or "").strip()
                reward.give(ctx, row, reason, key, chosen)
            elif code == "take_back":
                reward.take_back(ctx, row, reason, key)
            else:
                do(ctx, record_id, reason)
        except service.ReferralError:
            raise ActionRefused(_NOT_NOW) from None
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=str(ctx.actor.id),
            action=f"referrals.referral.{code}",
            entity_type="referral",
            entity_id=str(record_id),
            details={"reason": reason} if reason else {},
        )
        return Answer(DONE, record_id, ctx.actor_id, datetime.now(UTC), str(row.status))

    record_actions.carried_by(
        Referral,
        code,
        run,
        moves_value=code in ("reward", "take_back"),
        inside=True,  # each writes the status itself
    )


def wire(module: Any) -> None:
    record_actions.actions_of(
        Referral,
        module=module,
        # the referrer's billing account is locked with the referral
        steps={
            "reward": record_actions.Step(also=reward.locked_with),
            "take_back": record_actions.Step(
                also=reward.locked_with_credit, person_only=True
            ),
        },
    )
    for code, do in (("qualify", _qualify), ("reject", _reject)):
        _carried(code, do)
    _carried("reward", None)
    _carried("take_back", None)
