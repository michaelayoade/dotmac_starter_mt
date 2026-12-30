"""A person's own tax, pension, identity or housing number changes when HR
agrees. The new number waits sealed; the setting switches the wait off."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.doctype_resource import OwnSecret
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.record_actions import Step
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_people import work
from dotmac_people.models import Employee
from dotmac_people.own_work import note_own, second_person
from dotmac_people.records import (
    EmployeePrivate,
    NumberChange,
    NumberChangeStatus,
    PrivateNumber,
)
from dotmac_people.settings import DOMAIN

NUMBERS_WAIT = SettingSpec(
    domain=DOMAIN,
    key="staff_numbers_wait_for_hr",
    value_type=SettingValueType.boolean,
    default=True,
    label="HR agrees a change to a person's own numbers",
    description="Tax, pension, identity and housing numbers given on My details.",
)
register_specs([NUMBERS_WAIT])

#: Deciding a number asks to see it too; the Show itself is recorded.
SHOW = "people.private.show"
#: Party's word on a number, where Party is composed (``party_link``).
_NUMBER_WORD: list[Callable[..., str]] = []


def bind_number_word(word: Callable[..., str]) -> None:
    _NUMBER_WORD[:] = [word]


_CANT = "You can't decide this."

REFUSED = NoticeDeclaration(
    code="people.number_change_refused",
    label="A change of your own number was refused",
    variables=("what", "reason"),
    audiences=("person",),
    outside=(),
    sample={"what": "Tax number", "reason": "It does not match the certificate."},
)
REFUSED_TEXT = MessageText(
    REFUSED.code,
    "Your change was refused: {what}",
    "The change of your {what} was refused. {reason}",
)

#: which -> (column on the private record, its moment, the words)
_HELD = {
    PrivateNumber.TAX: ("tax_secret_sealed", "tax_changed", "Tax number"),
    PrivateNumber.PENSION: (
        "pension_secret_sealed",
        "pension_changed",
        "Pension number",
    ),
    PrivateNumber.IDENTITY: (
        "identity_secret_sealed",
        "identity_changed",
        "Identity number",
    ),
    PrivateNumber.HOUSING: (
        "housing_secret_sealed",
        "housing_changed",
        "Housing fund number",
    ),
}


def _open(
    db: Session, tenant_id: UUID, employee_id: UUID, which: str
) -> NumberChange | None:
    # locked: one decided in this very second is no longer the one waiting
    return db.scalar(
        select(NumberChange)
        .where(
            NumberChange.tenant_id == tenant_id,
            NumberChange.employee_id == employee_id,
            NumberChange.which == which,
            NumberChange.status == NumberChangeStatus.ASKED,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def waiting(db: Session, tenant_id: UUID, employee_id: UUID) -> dict[str, str]:
    """``column -> words`` of the numbers that wait for HR."""
    asked = db.scalars(
        select(NumberChange.which).where(
            NumberChange.tenant_id == tenant_id,
            NumberChange.employee_id == employee_id,
            NumberChange.status == NumberChangeStatus.ASKED,
        )
    )
    return {
        _HELD[PrivateNumber(which)][0]: _HELD[PrivateNumber(which)][2]
        for which in asked
    }


def refused(db: Session, tenant_id: UUID, employee_id: UUID) -> list[tuple[str, str]]:
    """``(words, what was said)`` of each number whose latest change HR refused."""
    latest: dict[str, NumberChange] = {}
    for row in db.scalars(
        select(NumberChange)
        .where(
            NumberChange.tenant_id == tenant_id,
            NumberChange.employee_id == employee_id,
        )
        .order_by(NumberChange.created_at)
    ):
        latest[row.which] = row
    private = db.scalar(
        select(EmployeePrivate).where(
            EmployeePrivate.tenant_id == tenant_id,
            EmployeePrivate.employee_id == employee_id,
        )
    )
    said = []
    for which, row in latest.items():
        _, changed, words = _HELD[PrivateNumber(which)]
        since = None if private is None else getattr(private, changed)
        # changed after the refusal, by whatever road: nothing left to say
        if row.status == NumberChangeStatus.REFUSED and not (
            since and row.decided_at and since >= row.decided_at
        ):
            said.append((words, f"not changed: {row.refusal}"))
    return said


def _own(which: PrivateNumber) -> OwnSecret:
    column, changed, words = _HELD[which]

    def is_set(ctx: ListContext, record_id: UUID) -> bool:
        row = ctx.db.get(EmployeePrivate, record_id)
        return row is not None and getattr(row, column) is not None

    def put(ctx: ListContext, record_id: UUID, value: str) -> None:
        row: Any = ctx.db.get(EmployeePrivate, record_id, with_for_update=True)
        if not resolve(ctx.db, NUMBERS_WAIT, tenant_id=ctx.tenant_id):
            # what waits is older than this one: closed, its number dropped
            if older := _open(ctx.db, ctx.tenant_id, row.employee_id, which):
                # imported here: the manifest stands on this file
                from dotmac_people.manifest import module

                with acting(
                    ctx.db, module, NumberChange, "refuse", cause="given_again"
                ):
                    older.new_secret_sealed = None
                    older.status = NumberChangeStatus.REFUSED
                    older.refusal = "Given again"
                    older.decided_at = ctx.now
            put_secret(row, column, value)
            setattr(row, changed, ctx.now)
            ctx.db.flush()
            return
        asked = _open(ctx.db, ctx.tenant_id, row.employee_id, which)
        if asked is None:
            asked = NumberChange(
                tenant_id=ctx.tenant_id,
                employee_id=row.employee_id,
                which=which,
                status=NumberChangeStatus.ASKED,
            )
            ctx.db.add(asked)
            ctx.db.flush()
        # given again before HR decides: the later one is what waits
        put_secret(asked, "new_secret_sealed", value)
        asked.new_changed = ctx.now
        ctx.db.flush()

    return OwnSecret(T(f"people.number.{which.value}", words), is_set, put)


OWN_SECRETS = {_HELD[which][0]: _own(which) for which in PrivateNumber}


def _checked(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What a check by a connection said about the number that waits. Empty
    where none was asked, or the app has no integrator."""
    if not viewer.holds(SHOW) or not _NUMBER_WORD:
        return {}
    rows = db.execute(
        select(NumberChange, Employee.party_id)
        .join(Employee, Employee.id == NumberChange.employee_id)
        .where(
            NumberChange.tenant_id == scope.tenant_id,
            NumberChange.id.in_(ids),
            NumberChange.which == PrivateNumber.IDENTITY,
        )
    ).all()
    found: dict[Any, str] = {}
    for row, party_id in rows:
        number = open_secret_of(row, "new_secret_sealed")
        if number is None:
            continue
        try:
            word = _NUMBER_WORD[0](
                db,
                scope=TenantScope(scope.tenant_id),
                party_id=party_id,
                number=number,
            )
        except ImportError:  # an app without the integrator
            return {}
        if word:
            found[row.id] = word
    return found


def _check_column() -> Any:
    made = computed(
        "check_result",
        "Identity check",
        _checked,
        label_id="number_change.check_result",
    )
    return replace(
        made,
        column=replace(
            made.column, private=True, uses=Use.LIST | Use.PAGE, permission=SHOW
        ),
    )


CHECKED = _check_column()


def _may_see(db: Session, tenant_id: UUID, actor: UUID) -> bool:
    tenant, party = db.get(Tenant, tenant_id), db.get(Party, actor)
    if tenant is None or party is None:
        return False
    return authorize_party(db, tenant=tenant, party=party, code=SHOW)


def _may_not(locked: Any, row: NumberChange) -> str | None:
    db = object_session(row)
    assert db is not None
    if not _may_see(db, row.tenant_id, UUID(locked.actor_id)):
        return _CANT
    employee = db.get(Employee, row.employee_id)
    assert employee is not None
    if employee.party_id == UUID(locked.actor_id) and second_person(db, row.tenant_id):
        return "Somebody else decides this."
    return None


def _decide(
    locked: Any, row: NumberChange, to: NumberChangeStatus, reason: str = ""
) -> None:
    db = object_session(row)
    assert db is not None
    employee = work._locked(db, row.tenant_id, row.employee_id)
    db.refresh(row)
    actor = UUID(locked.actor_id)
    if row.status != NumberChangeStatus.ASKED:
        raise ConflictError("It is decided already.", code="blocked")
    if why := _may_not(locked, row):
        raise ConflictError(why, code="blocked")
    if to is NumberChangeStatus.AGREED:
        private: Any = db.scalar(
            select(EmployeePrivate)
            .where(
                EmployeePrivate.tenant_id == row.tenant_id,
                EmployeePrivate.employee_id == employee.id,
            )
            .with_for_update()
        )
        value = open_secret_of(row, "new_secret_sealed")
        if private is None or value is None:
            raise ConflictError("There is nothing to agree.", code="blocked")
        column, changed, _ = _HELD[PrivateNumber(row.which)]
        since = getattr(private, changed)
        if since is not None and row.new_changed and since > row.new_changed:
            raise ConflictError(
                "The number has changed since this was asked. Refuse it.",
                code="blocked",
            )
        put_secret(private, column, value)
        setattr(private, changed, datetime.now(UTC))
    if employee.party_id == actor:
        note_own(db, row.tenant_id, actor, "number_change", row.id)
    # a decided number is kept in one place only
    row.new_secret_sealed = None
    row.status = to
    row.decided_by, row.decided_at = actor, datetime.now(UTC)
    if to is NumberChangeStatus.REFUSED:
        row.refusal = reason
        words = _HELD[PrivateNumber(row.which)][2]
        raise_notice(
            db,
            row.tenant_id,
            REFUSED.code,
            key=f"{REFUSED.code}:{row.id}",
            values={"what": words, "reason": reason},
            audiences={"person": [employee.party_id]},
            now=row.decided_at,
        )
    db.flush()


def _agree(locked: Any, row: NumberChange, value: Any, now: Any) -> tuple[()]:
    _decide(locked, row, NumberChangeStatus.AGREED)
    return ()


def _refuse(locked: Any, row: NumberChange, value: Any, now: Any) -> tuple[()]:
    reason = value.reason.strip()[:400]
    if not reason:
        raise ConflictError("Say why it is refused.", code="blocked")
    _decide(locked, row, NumberChangeStatus.REFUSED, reason)
    return ()


STEPS: dict[str, Step] = {
    "agree": Step(blocked=_may_not, rule=_agree),
    "refuse": Step(blocked=_may_not, rule=_refuse),
}

__all__ = [
    "NUMBERS_WAIT",
    "OWN_SECRETS",
    "REFUSED",
    "SHOW",
    "STEPS",
    "refused",
    "waiting",
]
