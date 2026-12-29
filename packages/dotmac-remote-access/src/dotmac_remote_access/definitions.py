"""Remote access asked, given and ended, said beside its tables. The same person
may ask and give: nothing needs a second person."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    existing,
    kept,
    kind,
    link,
    moment,
    none,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_remote_access import service
from dotmac_remote_access.contracts import RemoteAccessRequestInput
from dotmac_remote_access.models import (
    GrantState,
    RemoteAccessGrant,
    RemoteAccessRequest,
)
from dotmac_remote_access.settings import LONGEST_MINUTES

READ: Final = "remote_access.read"
ASK: Final = "remote_access.ask"
GIVE: Final = "remote_access.give"
END: Final = "remote_access.end"
AUDIT_ASKED: Final = "remote_access.request.create"
AUDIT_REFUSED: Final = "remote_access.request.refuse"
AUDIT_GIVEN: Final = "remote_access.grant.give"
AUDIT_ENDED: Final = "remote_access.grant.end"
AUDIT_BY_HAND: Final = "remote_access.grant.end_by_hand"
_SHOWN: Final = Use.LIST | Use.PAGE
_PICKED: Final = _SHOWN | Use.FILTER

# The module writes its own audit events.
audited(
    record=False,
    private=("request_key", "request_digest", "scopes", "approval_evidence_ref"),
)(RemoteAccessRequest)
audited(record=False, private=("scopes",))(RemoteAccessGrant)


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"remote_access.{code}", said)


_UNAVAILABLE: Final = _word("refused.unavailable", "Not available here.")
_CANNOT: Final = _word("refused.cannot", "That can't be done for this now.")
_TOO_LONG: Final = _word(
    "refused.too_long", "That is longer than access may be given for."
)

existing(
    RemoteAccessRequest,
    kind(
        "remote_access_request",
        "Remote access request",
        read=READ,
        change=ASK,
        ends=kept("Who asked for access, why and what was said."),
        lifecycle=none("given or refused by its actions"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="target_ref",
        never_from_file="It asks for access to a device.",
    ),
    forms=True,
    private=("request_key", "request_digest", "scopes", "approval_evidence_ref"),
    target_ref=text("Device or site", 240, uses=_SHOWN | Use.SEARCH | Use.CREATE),
    purpose=text("Why it is needed", 2000, uses=Use.PAGE),
    requester_ref=text("Asked by", 200, uses=Use.PAGE),
    status=text("Status", 24, uses=_PICKED),
    requested_at=moment("Asked", uses=_PICKED | Use.SORT),
    approved_at=moment("Given", uses=Use.PAGE),
)

existing(
    RemoteAccessGrant,
    kind(
        "remote_access_grant",
        "Access grant",
        read=READ,
        change=GIVE,
        ends=kept("Who was given access, to what and until when."),
        lifecycle=none("ended by its action or its time"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="target_ref",
        plural="Access grants",
    ),
    forms=True,
    private=("scopes",),
    target_ref=text("Device or site", 240, uses=_SHOWN | Use.SEARCH),
    request_id=link("remote_access_request", "Request", uses=_PICKED),
    status=choice("Device", GrantState, default=GrantState.OPENING, uses=_PICKED),
    admitted_at=moment("From", uses=_SHOWN),
    expires_at=moment("Until", uses=_PICKED | Use.SORT),
    revoked_at=moment("Ended", uses=Use.PAGE),
    confirmed_at=moment("Device confirmed open", uses=Use.PAGE),
    closed_at=moment("Device confirmed closed", uses=Use.PAGE),
    told_at=moment("Person told", uses=Use.PAGE),
    closing_blocked=text("Why it cannot be shut", 200, uses=Use.PAGE),
    revocation_reason=text("Ended because", 2000, uses=Use.PAGE),
)


def _audit(ctx: ListContext, action: str, entity_id: object, **details: object) -> None:
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=action,
        entity_type="remote_access",
        entity_id=str(entity_id),
        details=dict(details),
    )


def _do(command: Callable[[], Any]) -> Any:
    try:
        return command()
    except service.AccessRefused:
        raise ActionRefused(_CANNOT) from None


def _ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    if not service.available():
        raise ActionRefused(_UNAVAILABLE)
    made = _do(
        lambda: service.create_request(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RemoteAccessRequestInput(
                request_key=f"{ctx.actor_id}:{record_id}",
                target_ref=values["target_ref"].strip(),
                purpose=values["need"].strip(),
                scopes=tuple(
                    s.strip() for s in values["scope"].split(",") if s.strip()
                ),
                requester_ref=ctx.actor_id,
            ),
            requested_at=ctx.now,
        )
    )
    _audit(ctx, AUDIT_ASKED, made.id, target=made.target_ref)
    return made.id


def _give(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not service.available():
        raise ActionRefused(_UNAVAILABLE)
    minutes = int(values["minutes"])
    if not 1 <= minutes <= resolve(ctx.db, LONGEST_MINUTES, tenant_id=ctx.tenant_id):
        raise ActionRefused(_TOO_LONG)
    asked = ctx.db.get(RemoteAccessRequest, record_id)
    grant, _intent = _do(
        lambda: service.admit_request(
            ctx.db,
            tenant_id=ctx.tenant_id,
            request_id=record_id,
            approval_evidence_ref=f"party:{ctx.actor_id}",
            # the version check of the action keeps this the request that was seen
            approved_request_digest=asked.request_digest,
            duration=timedelta(minutes=minutes),
            admitted_at=ctx.now,
        )
    )
    _audit(ctx, AUDIT_GIVEN, grant.id, minutes=minutes)


def _refuse(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.refuse_request(
            ctx.db, tenant_id=ctx.tenant_id, request_id=record_id
        )
    )
    _audit(ctx, AUDIT_REFUSED, record_id)


def _end(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.revoke_grant(
            ctx.db,
            tenant_id=ctx.tenant_id,
            grant_id=record_id,
            revoked_at=ctx.now,
            actor_ref=ctx.actor_id,
            reason=values["why"],
        )
    )
    _audit(ctx, AUDIT_ENDED, record_id)


def _by_hand(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.end_by_hand(
            ctx.db,
            tenant_id=ctx.tenant_id,
            grant_id=record_id,
            reason=values["why"],
        )
    )
    _audit(ctx, AUDIT_BY_HAND, record_id)


REQUEST: Final = resource(
    RemoteAccessRequest,
    create=_ask,
    changes=False,
    ask=(
        ActionField(
            "need",
            _word("ask.need", "Why it is needed"),
            "textarea",
            required=True,
            max_length=2000,
        ),
        ActionField(
            "scope",
            _word("ask.scope", "What may be done"),
            required=True,
            max_length=200,
        ),
    ),
    actions=(
        record_kind.action(
            "give",
            _word("action.give", "Give access"),
            GIVE,
            _give,
            ask=(
                ActionField(
                    "minutes",
                    _word("ask.minutes", "For how many minutes"),
                    "number",
                    required=True,
                    min_value=1,
                ),
            ),
            refusals=(_UNAVAILABLE, _TOO_LONG, _CANNOT),
        ),
        record_kind.action(
            "refuse",
            _word("action.refuse", "Refuse"),
            GIVE,
            _refuse,
            refusals=(_CANNOT,),
            confirm=_word("confirm.refuse", "Refuse this request?"),
        ),
    ),
)
GRANT: Final = resource(
    RemoteAccessGrant,
    changes=False,
    actions=(
        record_kind.action(
            "end",
            _word("action.end", "End now"),
            END,
            _end,
            ask=(
                ActionField(
                    "why", _word("ask.why", "Reason"), required=True, max_length=200
                ),
            ),
            refusals=(_CANNOT,),
            applies_to=lambda row: row["status"] in ("opening", "open"),
            unavailable=_CANNOT,
        ),
        record_kind.action(
            "end_by_hand",
            _word("action.end_by_hand", "Not confirmed: end by hand"),
            END,
            _by_hand,
            ask=(
                ActionField(
                    "why", _word("ask.why", "Reason"), required=True, max_length=200
                ),
            ),
            refusals=(_CANNOT,),
            applies_to=lambda row: row["status"] == "not_confirmed_closed",
            unavailable=_CANNOT,
        ),
    ),
)
RESOURCES: Final = (REQUEST, GRANT)

__all__ = ["ASK", "END", "GIVE", "READ", "RESOURCES"]


history_word("remote_access", "remote_access_grant", "remote_access_request")
