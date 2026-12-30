"""Identity details as a record, under their own rights.

The number is the framework's hidden field: it shows as Set or Not set, and
showing it is a right of its own, recorded each time. Everything else is written
by ``dotmac_party.identity``. Checking a number goes through the integrator.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_party import identity, openers
from dotmac_party.contracts import (
    PartyChangeRefused,
    PartyInvariantError,
    PartyNotFound,
)
from dotmac_party.lists import SEE_ALL, identity_rows_seen
from dotmac_party.models import PartyIdentity

__all__ = ["IDENTITY"]

_REFUSED: Final = T("party.identity.refused", "These details cannot be saved")
_NOT_CHECKED: Final = T(
    "party.identity.not_asked",
    "Not asked: the number is set and consent recorded first, and only so many "
    "checks an hour",
)
_OWN_ANSWER: Final = T("party.identity.own_answer", "Somebody else accepts your own")
_NO_REASON: Final = T("party.identity.no_reason", "Say why you accept it")
_NOTHING_TO_ACCEPT: Final = T(
    "party.identity.nothing_to_accept", "There is no differing answer to accept"
)
_NO_CHECK: Final = T("party.identity.no_check", "No identity check is set up")
#: Question to column: a question may not carry a column's name.
_ASKED: Final = {
    "born_on": "date_of_birth",
    "their_gender": "gender",
    "tax_no": "tax_number",
    "passed_on": "died_on",
}


def _said(value: Any) -> Any:
    return None if value in (None, "") else value


def _write(ctx: ListContext, party_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        identity.set_identity(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            through=openers.through_any(ctx.db, ctx.tenant_id, party_id, ctx.can),
            party_id=party_id,
            **{
                column: _said(values[asked])
                for asked, column in {**_ASKED, "website": "website"}.items()
                if asked in values
            },
        )
    except (PartyChangeRefused, PartyInvariantError, PartyNotFound):
        raise ActionRefused(_REFUSED) from None


def _of_party(ctx: ListContext, party_id: UUID) -> PartyIdentity | None:
    return ctx.db.scalar(
        sa.select(PartyIdentity).where(
            PartyIdentity.tenant_id == ctx.tenant_id,
            PartyIdentity.party_id == party_id,
        )
    )


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    party_id = UUID(str(values["party_id"]))
    if _of_party(ctx, party_id) is None:
        _write(ctx, party_id, values)
    made = _of_party(ctx, party_id)
    if made is None:
        raise ActionRefused(_REFUSED)
    return made.id


def _row(ctx: ListContext, record_id: UUID) -> PartyIdentity:
    row = ctx.db.get(PartyIdentity, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_REFUSED)
    return row


def _change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _write(ctx, _row(ctx, record_id).party_id, values)


def _details(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    # only what was typed is written: an empty box keeps what is there
    typed = {n: v for n, v in values.items() if n in _ASKED and v not in (None, "")}
    _write(ctx, _row(ctx, record_id).party_id, typed)


def _shown(name: str, label: str, column: str) -> Any:
    """A personal detail, never chosen by default in a layout or a connection.
    Besides its right, the identity right of every running record that opens the
    person is asked, as for the number."""

    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        rows = db.execute(
            sa.select(
                PartyIdentity.id,
                PartyIdentity.party_id,
                getattr(PartyIdentity, column),
            ).where(
                PartyIdentity.tenant_id == scope.tenant_id,
                PartyIdentity.id.in_(ids),
            )
        ).all()
        rows = [row for row in rows if row[2] is not None]
        seen = openers.identity_visible(
            db,
            scope.tenant_id,
            {row[1] for row in rows},
            viewer.holds,
            person=viewer.person_id,
        )
        return {row_id: str(value) for row_id, party, value in rows if party in seen}

    made = computed(name, label, read, label_id=f"party_identity.{name}")
    return replace(
        made,
        column=replace(
            made.column,
            private=True,
            uses=Use.LIST | Use.PAGE,
            permission="party.identity.show",
        ),
    )


def _consent(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        identity.record_consent(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            party_id=_row(ctx, record_id).party_id,
            how=str(values.get("how") or ""),
        )
    except (PartyChangeRefused, PartyInvariantError):
        raise ActionRefused(_REFUSED) from None


def _check(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Ask the provider chosen on the connections page about the number set."""
    try:
        identity.ask_identity_check(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            party_id=_row(ctx, record_id).party_id,
        )
    except identity.NoIdentityCheck:
        raise ActionRefused(_NO_CHECK) from None
    except (PartyChangeRefused, PartyInvariantError):
        raise ActionRefused(_NOT_CHECKED) from None


def _accept(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    party_id = _row(ctx, record_id).party_id
    if party_id == UUID(ctx.actor_id):
        raise ActionRefused(_OWN_ANSWER)
    reason = str(values.get("why") or "").strip()
    if not reason:
        raise ActionRefused(_NO_REASON)
    try:
        identity.accept_difference(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            party_id=party_id,
            reason=reason,
        )
    except identity.NoIdentityCheck:
        raise ActionRefused(_NO_CHECK) from None
    except (PartyChangeRefused, PartyInvariantError):
        raise ActionRefused(_NOTHING_TO_ACCEPT) from None


def _checked(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The result, with the day and the provider; nothing else is shown."""
    rows = db.execute(
        sa.select(PartyIdentity.id, PartyIdentity.party_id).where(
            PartyIdentity.tenant_id == scope.tenant_id, PartyIdentity.id.in_(ids)
        )
    ).all()
    found: dict[Any, str] = {}
    for row_id, party_id in rows:
        try:
            word, at, _, provider = identity.check_word(
                db,
                scope=scope,
                can=viewer.holds,
                party_id=party_id,
                person=viewer.person_id,
            )
        except PartyChangeRefused:
            continue
        said = [
            word,
            "" if at is None else company_day(db, scope.tenant_id, at).isoformat(),
            provider,
        ]
        found[row_id] = ", ".join(part for part in said if part)
    return found


def _check_result() -> Any:
    made = computed(
        "check_result",
        "Identity check",
        _checked,
        label_id="party_identity.check_result",
    )
    return replace(
        made,
        column=replace(
            made.column,
            private=True,
            uses=Use.PAGE,
            permission=identity.CHECK_RIGHT,
        ),
    )


def _may_show(ctx: ListContext, row: Any, name: str) -> bool:
    """Read as the other details are: the number is not reached around them."""
    return bool(
        openers.identity_visible(
            ctx.db,
            ctx.tenant_id,
            {row.party_id},
            ctx.can,
            person=UUID(ctx.actor_id),
        )
    )


IDENTITY: Final = resource(
    cast(Any, PartyIdentity),
    sees_all=SEE_ALL,
    own=identity_rows_seen,
    asks_rights=openers.opening_rights,
    show_guard=_may_show,
    create=_make,
    change=_change,
    refusals=(_REFUSED,),
    computed=(
        _shown("birth_date", "Date of birth", "date_of_birth"),
        _shown("gender_said", "Gender", "gender"),
        _shown("tax_reference", "Tax number", "tax_number"),
        _shown("consent_words", "How they consented", "consent_how"),
        _check_result(),
    ),
    actions=(
        action(
            "check",
            T("party.identity.check", "Check the number"),
            identity.CHECK_RIGHT,
            _check,
            confirm=T(
                "party.identity.check.effect",
                "The number, the name and the date of birth go to the provider, "
                "which may charge for it.",
            ),
            refusals=(_NOT_CHECKED, _NO_CHECK),
        ),
        action(
            "accept_difference",
            T("party.identity.accept", "Accept although it does not match"),
            identity.CHECK_RIGHT,
            _accept,
            confirm=T(
                "party.identity.accept.effect",
                "You have compared what differs. Your name and the time are kept.",
            ),
            ask=(
                ActionField(
                    "why",
                    T("party.identity.accept_why", "Why it is right all the same"),
                    "textarea",
                    required=True,
                ),
            ),
            refusals=(_NOTHING_TO_ACCEPT, _NO_CHECK, _OWN_ANSWER, _NO_REASON),
        ),
        action(
            "details",
            T("party.identity.details", "Personal details"),
            "party.identity.change",
            _details,
            ask=(
                ActionField(
                    "born_on", T("party.identity.born_on", "Date of birth"), "date"
                ),
                ActionField(
                    "their_gender",
                    T("party.identity.their_gender", "Gender"),
                    "select",
                    options=tuple(
                        (code, T(f"party.gender.{code}", code.replace("_", " ")))
                        for code in identity.GENDERS
                    ),
                ),
                ActionField("tax_no", T("party.identity.tax_no", "Tax number")),
                ActionField(
                    "passed_on", T("party.identity.passed_on", "Date of death"), "date"
                ),
            ),
            refusals=(_REFUSED,),
        ),
        action(
            "consent",
            T("party.identity.consent", "Record consent"),
            "party.identity.change",
            _consent,
            ask=(
                ActionField(
                    "how",
                    T("party.identity.consent.how", "How they consented"),
                    required=True,
                ),
            ),
            refusals=(_REFUSED,),
        ),
    ),
)
