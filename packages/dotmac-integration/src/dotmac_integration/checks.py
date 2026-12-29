"""Ask a provider about a value where it is entered: an account, an identity.

The web process cannot open a connection's secrets, so a question is stored
sealed, the worker asks, and the answer is kept on the same row. The number is
never stored in the clear: the row keeps its last four and a keyed fingerprint,
and the sealed question is erased once it is answered. So "checked" holds only
while the fingerprint fits the number now in use; a number changed by any road
reads as not checked.

The caller decides who may ask: it is the right to change the field. Nothing
here is reachable over HTTP by itself.

Which connection answers a capability is a setting. No answer is never a good
one: whatever goes wrong is "not checked".
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import unicodedata
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.app_keys import register_sealed_store
from dotmac_kernel.contributions import (
    ContributionError,
    ExtensionPoint,
    active_contributions,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_crypto import (
    SEALED_PREFIX,
    SealContext,
    SealedValueError,
    open_secret,
    seal_secret,
)
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingSpec,
    SettingValueType,
    StrictSettingResolutionError,
    register_specs,
    resolve,
    resolve_strict,
    write_owned,
)
from sqlalchemy import JSON, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_integration.connector_source import connector_registry
from dotmac_integration.handshake import SCOPE_KIND
from dotmac_integration.models import SCHEMA, _organisation
from dotmac_integration.operations import record_operation
from dotmac_integration.planes import bindings, installations
from dotmac_integration.sealed_inputs import destination_of
from dotmac_integration.spi import QueryResult, QueryStatus

TASK: Final = "integration:value_check"
WAITING: Final = "waiting"
FITS: Final = "fits"
DIFFERS: Final = "differs"
NOT_FOUND: Final = "not_found"
NOT_CHECKED: Final = "not_checked"
#: A question that asks for something, not about a value: the list of banks.
ANSWERED: Final = "answered"
STATUSES: Final = (WAITING, FITS, DIFFERS, NOT_FOUND, NOT_CHECKED, ANSWERED)
#: A question nobody answered within this is given up and erased.
_GIVE_UP_AFTER: Final = timedelta(hours=1)
_NUMBER: Final = re.compile(r"[A-Za-z0-9]{4,34}")

PER_PERSON_PER_HOUR: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="value_check.per_person_per_hour",
    value_type=SettingValueType("integer"),
    default=30,
    label="Checks one person may ask for in an hour",
    description="Account and identity checks one person may start in an hour.",
    min_value=1,
    max_value=10000,
)
CONSENT_REQUIRED: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="value_check.consent_required",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Ask only with the person's recorded consent",
    description="An identity is checked only when the person's consent is recorded.",
)
CHECK_ALL: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="value_check.check_all",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Check every value on record",
    description="Ask about every value not checked yet. Each question may cost.",
)
CHECK_ALL_PER_RUN: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="value_check.check_all_per_minute",
    value_type=SettingValueType("integer"),
    default=60,
    label="Questions a minute when checking everything",
    description="How many values are asked about each minute.",
    min_value=1,
    max_value=600,
)
#: Who asks when nobody does: the scheduled check of everything.
SCHEDULE: Final = UUID(int=0)
#: A value that could not be checked is asked about again after this.
_AGAIN_AFTER: Final = timedelta(days=1)
#: Which connection answers each capability.
ANSWERERS: Final[SettingSpec[Any]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="value_check.providers",
    value_type=SettingValueType("json"),
    default={},
    label="Provider of each check",
    description="Which connection answers each kind of check.",
    owned_by="integration.connections",
    change_in="the connection's page",
)
#: A check is kept as evidence: the result, the day and who answered stay. The
#: number's last four and fingerprint say which number that was, and are erased
#: after this many days (0: kept).
KEEP_IDENTIFIERS_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="value_check.keep_person_identifiers_days",
    value_type=SettingValueType("integer"),
    default=365,
    label="Days a checked identity number stays recognisable",
    description="After this only the result, day and provider are kept. 0: kept.",
    min_value=0,
    max_value=36500,
)
register_specs([KEEP_IDENTIFIERS_DAYS])
register_specs(
    [PER_PERSON_PER_HOUR, CONSENT_REQUIRED, CHECK_ALL, CHECK_ALL_PER_RUN, ANSWERERS]
)


class TenantValueCheck(Base):
    """One check of one value of one record, and what came of it."""

    __tablename__ = "tenant_value_checks"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_value_checks_id"),
        sa.Index(
            "ix_tenant_value_checks_record",
            "tenant_id",
            "record_type",
            "record_id",
            "field",
            "asked_at",
        ),
        sa.Index("ix_tenant_value_checks_asker", "tenant_id", "asked_by", "asked_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _organisation()
    capability_id: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    record_type: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    record_id: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    field: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    last_four: Mapped[str] = mapped_column(sa.String(4), nullable=False)
    fingerprint: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    installation_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    provider: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    code: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    answer: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    #: The question, sealed for the worker. Erased once answered.
    sealed_value: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    asked_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    answered_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    #: When and how the person agreed to be checked.
    consent_on: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    consent_how: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    confirmed_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )


@dataclass(frozen=True, slots=True, repr=False)
class CheckRow:
    """One value on record that can be checked."""

    record_id: str
    number: str
    bank_code: str = ""
    expected_name: str = ""


@dataclass(frozen=True, slots=True)
class CheckSource:
    """A module's records that hold a value to check, so that all of them can
    be. ``rows(db, tenant_id, after, limit)`` returns ``CheckRow``s in the
    order of ``record_id``, those after ``after``."""

    code: str
    capability_id: str
    record_type: str
    field: str
    rows: Callable[[Any, UUID, str, int], Sequence[CheckRow]]


SOURCE_POINT: Final = "integration.check_sources"
SOURCE_EXTENSION_POINT: Final = ExtensionPoint(
    SOURCE_POINT, CheckSource, key="code", names={"record_type": "record"}
)


class CheckRefused(ValueError):
    """Carries a sentence for the person; never the value asked about."""


@dataclass(frozen=True, slots=True)
class Consent:
    """The person's agreement: the day, and how it was given."""

    on: date
    how: str


@dataclass(frozen=True, slots=True)
class Subject:
    """The field of one record whose value is asked about."""

    record_type: str
    record_id: str
    field: str


def _scope(tenant_id: UUID) -> SettingScope:
    return SettingScope(
        kind=SCOPE_KIND,
        tenant_id=tenant_id,
        scope_id=uuid.uuid5(tenant_id, "value_check.providers"),
    )


def providers(db: Any, tenant_id: UUID) -> dict[str, str]:
    """``capability -> connection id``."""
    try:
        value = resolve_strict(db, ANSWERERS, scope=_scope(tenant_id))
    except StrictSettingResolutionError:
        return {}
    return dict(value or {})


def checks_of(plugin: Any) -> tuple[str, ...]:
    """The capabilities for which a person chooses this connection: the
    questions it answers and the payments it starts."""
    return (
        *getattr(plugin, "live_capabilities", ()),
        *getattr(plugin, "check_capabilities", ()),
        *getattr(plugin, "payment_capabilities", ()),
    )


def set_answers(
    db: Any,
    installation: Any,
    *,
    offered: Sequence[str],
    chosen: Sequence[str],
    actor_party_id: UUID,
) -> None:
    """Say which of the capabilities a connection offers it answers. Each has
    one provider: choosing here takes it from another."""
    tenant_id = installation.tenant_id
    mine = str(installation.id)
    held = {
        capability: at
        for capability, at in providers(db, tenant_id).items()
        if at != mine or capability not in offered
    }
    held.update({capability: mine for capability in chosen if capability in offered})
    write_owned(
        db,
        ANSWERERS,
        held,
        command="integration.connections",
        scope=_scope(tenant_id),
        changed_by=SettingChangeContext(actor_party_id=actor_party_id),
        reason="changed on the connection page",
    )


def fingerprint(
    tenant_id: UUID, capability_id: str, bank_code: str, number: str
) -> str:
    """Keyed, so that a short number cannot be found by trying every one. A
    new key makes every check read as not checked, which is the safe side."""
    from dotmac_kernel.config import settings

    key = hmac.digest(
        settings.session_hash_secret.encode(), b"integration.value_check.v1", "sha256"
    )
    said = json.dumps([str(tenant_id), capability_id, bank_code, _plain_number(number)])
    return hmac.new(key, said.encode(), hashlib.sha256).hexdigest()


def _plain_number(number: str) -> str:
    return "".join(number.split()).upper()


def _context(tenant_id: UUID, check_id: UUID) -> SealContext:
    hosts, port, mode = destination_of(None)
    return SealContext(tenant_id, check_id, "value-check", hosts, port, mode)


#: ``record_type`` of a question about a connection's own account: that
#: connection answers it, whichever is chosen for the capability.
CONNECTION: Final = "connection"
#: ``record_type`` of a question about a person.
PERSON: Final = "person"


def _own(record_type: str, record_id: str) -> str:
    return record_id if record_type == CONNECTION else ""


def _serving(
    db: Any, tenant_id: UUID, capability_id: str, connection_id: str = ""
) -> tuple[Any, Any] | None:
    """The chosen connection and its binding, if both are on."""
    chosen = connection_id or providers(db, tenant_id).get(capability_id)
    if not chosen:
        return None
    connected, bound = installations(tenant_id), bindings(tenant_id)
    row = db.execute(
        sa.select(connected, bound)
        .join(bound, bound.installation_id == connected.id)
        .where(
            connected.tenant_id == tenant_id,
            connected.id == UUID(chosen),
            connected.state == "enabled",
            bound.capability_id == capability_id,
            bound.state == "enabled",
        )
    ).first()
    return None if row is None else (row[0], row[1])


def _within_limit(db: Any, tenant_id: UUID, asked_by: UUID, moment: datetime) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(  # one person's asks are counted one at a time
            sa.select(
                sa.func.pg_advisory_xact_lock(
                    sa.func.hashtextextended(f"value_check:{tenant_id}:{asked_by}", 0)
                )
            )
        )
    if asked_by == SCHEDULE:
        return  # it has its own measure
    asked = db.scalar(
        sa.select(sa.func.count())
        .select_from(TenantValueCheck)
        .where(
            TenantValueCheck.tenant_id == tenant_id,
            TenantValueCheck.asked_by == asked_by,
            TenantValueCheck.asked_at > moment - timedelta(hours=1),
        )
    )
    if asked >= resolve(db, PER_PERSON_PER_HOUR, tenant_id=tenant_id):
        raise CheckRefused("Too many checks in the last hour")


def needs_consent(db: Any, tenant_id: UUID, capability_id: str) -> bool:
    """Whether asking needs the person's consent: the chosen connector says the
    capability is about a person, and the setting is on."""
    serving = _serving(db, tenant_id, capability_id)
    if serving is None:
        return False
    plugin = connector_registry().plugin(serving[0].connector_key)
    if capability_id not in getattr(plugin, "consent_capabilities", ()):
        return False
    return bool(resolve(db, CONSENT_REQUIRED, tenant_id=tenant_id))


def _start(
    db: Any,
    *,
    tenant_id: UUID,
    capability_id: str,
    subject: Subject,
    last_four: str,
    mark: str,
    question: Mapping[str, object],
    expected_name: str,
    asked_by: UUID,
    consent: Consent | None = None,
    connection_id: UUID | None = None,
) -> UUID:
    from dotmac_durable_timers import enqueue_task

    moment = datetime.now(UTC)
    _within_limit(db, tenant_id, asked_by, moment)
    if consent is not None and (
        not 1 <= len(consent.how.strip()) <= 200
        or consent.on > company_day(db, tenant_id, moment)
    ):
        raise CheckRefused("Say when and how the person agreed")
    if consent is None and needs_consent(db, tenant_id, capability_id):
        raise CheckRefused("Record the person's consent first")
    check = TenantValueCheck(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        capability_id=capability_id,
        record_type=subject.record_type,
        record_id=subject.record_id,
        field=subject.field,
        last_four=last_four,
        fingerprint=mark,
        status=WAITING,
        asked_by=asked_by,
        asked_at=moment,
        consent_on=None if consent is None else consent.on,
        consent_how=None if consent is None else consent.how.strip(),
    )
    own = str(connection_id or "") or _own(subject.record_type, subject.record_id)
    serving = _serving(db, tenant_id, capability_id, own)
    if serving is None:
        check.status, check.code, check.answered_at = NOT_CHECKED, "no_provider", moment
    else:
        connection = serving[0]
        check.installation_id = connection.id
        check.provider = connection.connector_key
        try:
            written = {"payload": dict(question), "expected": expected_name}
            if connection_id:
                written["of"] = str(connection_id)
            check.sealed_value = seal_secret(
                json.dumps(written),
                _context(tenant_id, check.id),
            )
        except SealedValueError:
            check.status, check.answered_at = NOT_CHECKED, moment
            check.code = "keys_unavailable"
    db.add(check)
    db.flush()
    record_operation(
        db,
        action="value_check.asked",
        entity_type="value_check",
        entity_id=str(check.id),
        details={
            "actor": None if asked_by == SCHEDULE else str(asked_by),
            "capability": capability_id,
            "record_type": subject.record_type,
            "record_id": subject.record_id,
            "field": subject.field,
        },
        tenant_id=tenant_id,
    )
    if check.status == WAITING:
        enqueue_task(
            db,
            tenant_id=tenant_id,
            task=TASK,
            args={"check_id": str(check.id), "slot": str(check.installation_id)},
            dedupe_key=str(check.id),
        )
    return check.id


def ask(
    db: Any,
    *,
    tenant_id: UUID,
    capability_id: str,
    subject: Subject,
    number: str,
    asked_by: UUID,
    bank_code: str = "",
    details: Mapping[str, str] | None = None,
    expected_name: str = "",
    consent: Consent | None = None,
    connection_id: UUID | None = None,
) -> UUID:
    """Start a check of ``number``; its row's id. The worker answers it.

    ``connection_id``: ask that connection and no other, whatever is chosen. Off,
    or without the ability, and the value is "not checked".

    ``expected_name`` is the person's or supplier's own name, never a name typed
    beside the number: a provider's holder name is compared with it, and with
    none given the answer is "differs". ``details`` are further things asked
    about, such as a name and a date of birth.
    """
    plain = _plain_number(number)
    if _NUMBER.fullmatch(plain) is None:
        raise CheckRefused("4 to 34 letters or digits")
    question: dict[str, object] = {**(details or {}), "number": plain}
    if bank_code:
        question["bank_code"] = bank_code
    return _start(
        db,
        tenant_id=tenant_id,
        capability_id=capability_id,
        subject=subject,
        last_four=plain[-4:],
        mark=fingerprint(tenant_id, capability_id, bank_code, plain),
        question=question,
        expected_name=expected_name,
        asked_by=asked_by,
        consent=consent,
        connection_id=connection_id,
    )


def ask_list(
    db: Any,
    *,
    tenant_id: UUID,
    capability_id: str,
    asked_by: UUID,
    connection_id: UUID | None = None,
    question: Mapping[str, object] | None = None,
    field: str = "",
) -> UUID:
    """Ask for a list, such as the banks a provider knows; with a connection,
    for a list of that connection's own account."""
    of = (CONNECTION, str(connection_id)) if connection_id else ("", "")
    return _start(
        db,
        tenant_id=tenant_id,
        capability_id=capability_id,
        subject=Subject(*of, field),
        last_four="",
        mark=fingerprint(tenant_id, capability_id, "", ""),
        question=question or {},
        expected_name="",
        asked_by=asked_by,
    )


def latest_list(
    db: Any, tenant_id: UUID, capability_id: str, connection_id: UUID | None = None
) -> Any:
    """The last list that was answered, or None."""
    query = sa.select(TenantValueCheck).where(
        TenantValueCheck.tenant_id == tenant_id,
        TenantValueCheck.capability_id == capability_id,
        TenantValueCheck.status == ANSWERED,
    )
    if connection_id:
        query = query.where(TenantValueCheck.record_id == str(connection_id))
    return db.execute(
        query.order_by(TenantValueCheck.asked_at.desc()).limit(1)
    ).scalar_one_or_none()


def check_of(
    db: Any,
    *,
    tenant_id: UUID,
    capability_id: str,
    subject: Subject,
    number: str,
    bank_code: str = "",
) -> Any:
    """The last check of this field that was about the number now in it, or
    None, which reads as not checked."""
    held = TenantValueCheck
    return db.execute(
        sa.select(held)
        .where(
            held.tenant_id == tenant_id,
            held.capability_id == capability_id,
            held.record_type == subject.record_type,
            held.record_id == subject.record_id,
            held.field == subject.field,
            held.fingerprint
            == fingerprint(tenant_id, capability_id, bank_code, number),
        )
        .order_by(held.asked_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def confirm(
    db: Any,
    *,
    tenant_id: UUID,
    check_id: UUID,
    actor_party_id: UUID,
    reason: str = "",
) -> None:
    """A person takes a differing answer as right. Recorded with who and when."""
    check = db.execute(
        sa.select(TenantValueCheck)
        .where(TenantValueCheck.tenant_id == tenant_id, TenantValueCheck.id == check_id)
        .with_for_update()
    ).scalar_one_or_none()
    if check is None:
        raise LookupError("no such check")
    if check.status != DIFFERS or check.confirmed_at is not None:
        raise CheckRefused("Nothing to confirm")
    check.confirmed_by = actor_party_id
    check.confirmed_at = datetime.now(UTC)
    db.flush()
    record_operation(
        db,
        action="value_check.confirmed",
        entity_type="value_check",
        entity_id=str(check.id),
        details={"actor": str(actor_party_id)} | ({"reason": reason} if reason else {}),
        tenant_id=tenant_id,
    )


def _words(name: str) -> set[str]:
    bare = unicodedata.normalize("NFKD", name)
    bare = "".join(c for c in bare if not unicodedata.combining(c)).casefold()
    return set(re.findall(r"[^\W_]+", bare))


def names_fit(expected: str, given: str) -> bool:
    """The same words in any order; the longer name may hold more. Two words
    must be shared, unless both names are one word."""
    a, b = _words(expected), _words(given)
    if not a or not b:
        return False
    if len(a) == 1 or len(b) == 1:
        return a == b
    return a <= b or b <= a


@dataclass(frozen=True, slots=True, repr=False)
class Question:
    """What the worker asks, opened from the row."""

    installation_id: UUID
    binding_id: UUID
    capability_id: str
    payload: Mapping[str, object]
    expected_name: str


def _waiting(db: Any, tenant_id: UUID, check_id: UUID) -> Any:
    return db.execute(
        sa.select(TenantValueCheck)
        .where(
            TenantValueCheck.tenant_id == tenant_id,
            TenantValueCheck.id == check_id,
            TenantValueCheck.status == WAITING,
        )
        .with_for_update()
    ).scalar_one_or_none()


def _close(check: Any, status: str, code: str | None = None) -> None:
    check.status, check.code = status, code
    check.answered_at = datetime.now(UTC)
    check.sealed_value = None


def take(db: Any, tenant_id: UUID, check_id: UUID) -> Question | None:
    """The waiting question, or None; one that cannot be asked is closed."""
    check = _waiting(db, tenant_id, check_id)
    if check is None:
        return None
    try:
        written = json.loads(
            open_secret(check.sealed_value, _context(tenant_id, check.id))
        )
    except (SealedValueError, ValueError, TypeError):
        _close(check, NOT_CHECKED, "keys_unavailable")
        return None
    # a question of one named connection stays its own
    own = str(written.get("of") or "") or _own(check.record_type, check.record_id)
    serving = _serving(db, tenant_id, check.capability_id, own)
    if serving is None or serving[0].id != check.installation_id:
        _close(check, NOT_CHECKED, "no_provider")
        return None
    return Question(
        installation_id=serving[0].id,
        binding_id=serving[1].id,
        capability_id=check.capability_id,
        payload=written["payload"],
        expected_name=written["expected"],
    )


def give_up(db: Any, tenant_id: UUID, check_id: UUID, code: str) -> None:
    check = _waiting(db, tenant_id, check_id)
    if check is not None:
        _close(check, NOT_CHECKED, code)


def finish(
    db: Any,
    tenant_id: UUID,
    check_id: UUID,
    result: QueryResult,
    *,
    expected_name: str,
) -> None:
    """Keep the answer. A check already closed is left as it is."""
    check = _waiting(db, tenant_id, check_id)
    if check is None:
        return
    if result.status in (QueryStatus.SUCCEEDED, QueryStatus.NOT_FOUND):
        from dotmac_integration import connections

        connections.mark_read(db, tenant_id, check.installation_id)
    if result.status is QueryStatus.NOT_FOUND:
        _close(check, NOT_FOUND)
        return
    if result.status is not QueryStatus.SUCCEEDED:
        _close(check, NOT_CHECKED, result.status.value)
        return
    answer = _plain(result.observation or {})
    holder, matches = answer.get("holder_name"), answer.get("matches")
    if isinstance(holder, str) and holder.strip():
        check.answer = {"holder_name": holder.strip()}
        _close(check, FITS if names_fit(expected_name, holder) else DIFFERS)
    elif isinstance(matches, dict) and matches:
        check.answer = {"matches": {str(k): v is True for k, v in matches.items()}}
        _close(check, FITS if all(v is True for v in matches.values()) else DIFFERS)
    elif isinstance(answer.get("provider_status"), str):
        check.answer = answer
        _close(check, ANSWERED)
    elif isinstance(answer.get("banks"), list):
        check.answer = {"banks": answer["banks"]}
        _close(check, ANSWERED)
    elif isinstance(answer.get("records"), list):
        check.answer = answer
        _close(check, ANSWERED)
    elif isinstance(answer.get("digest"), str):
        check.answer = answer
        _close(check, ANSWERED)
    elif isinstance(answer.get("templates"), list):
        check.answer = {"templates": answer["templates"]}
        _close(check, ANSWERED)
    else:
        _close(check, NOT_CHECKED, "answer_unusable")


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_plain(item) for item in value]
    return value


def expire_waiting(db: Any, tenant_id: UUID) -> int:
    """Close and erase questions no worker answered in time."""
    held = TenantValueCheck
    return db.execute(
        sa.update(held)
        .where(
            held.tenant_id == tenant_id,
            held.status == WAITING,
            held.asked_at < datetime.now(UTC) - _GIVE_UP_AFTER,
        )
        .values(
            status=NOT_CHECKED,
            code="not_asked_in_time",
            sealed_value=None,
            answered_at=datetime.now(UTC),
        )
    ).rowcount


def forget_identifiers(db: Any, tenant_id: UUID) -> int:
    """Erase the last four and the fingerprint of old checks about a person."""
    days = resolve(db, KEEP_IDENTIFIERS_DAYS, tenant_id=tenant_id)
    if not days:
        return 0
    held = TenantValueCheck
    return db.execute(
        sa.update(held)
        .where(
            held.tenant_id == tenant_id,
            held.record_type == PERSON,
            held.status != WAITING,
            held.fingerprint != "",
            held.asked_at < datetime.now(UTC) - timedelta(days=days),
        )
        .values(fingerprint="", last_four="")
    ).rowcount


def forgotten_check_of(
    db: Any, *, tenant_id: UUID, capability_id: str, subject: Subject, since: Any
) -> Any:
    """The last check of a field whose number is no longer recognisable, asked
    after ``since``, the day the number was last changed; or None. With no such
    day known, None: the result may be an earlier number's."""
    if since is None:
        return None
    held = TenantValueCheck
    query = sa.select(held).where(
        held.tenant_id == tenant_id,
        held.capability_id == capability_id,
        held.record_type == subject.record_type,
        held.record_id == subject.record_id,
        held.field == subject.field,
        held.fingerprint == "",
    )
    query = query.where(held.asked_at >= since)
    return db.execute(
        query.order_by(held.asked_at.desc()).limit(1)
    ).scalar_one_or_none()


def outcome_of(check: Any) -> dict[str, object]:
    """What a form shows beside the field: a label, its tone, whose name came
    back and whether the person must confirm. ``None`` is not checked."""
    status = NOT_CHECKED if check is None else check.status
    label, tone = {
        WAITING: ("Checking", "neutral"),
        FITS: ("Checked", "positive"),
        DIFFERS: ("Name differs", "warning"),
        NOT_FOUND: ("Not known to the bank", "negative"),
        NOT_CHECKED: ("Not checked", "neutral"),
        ANSWERED: ("Answered", "neutral"),
    }[status]
    confirmed = check is not None and check.confirmed_at is not None
    if confirmed:
        label, tone = "Differs, confirmed", "warning"
    answer = (None if check is None else check.answer) or {}
    return {
        "status": status,
        "label": label,
        "tone": tone,
        "holder_name": answer.get("holder_name"),
        "may_confirm": status == DIFFERS and not confirmed,
        "check_id": None if check is None else check.id,
    }


def _due(found: Any, moment: datetime) -> bool:
    if found is None:
        return True
    asked = found.asked_at
    if asked.tzinfo is None:  # SQLite keeps no zone
        asked = asked.replace(tzinfo=UTC)
    return found.status == NOT_CHECKED and asked < moment - _AGAIN_AFTER


def check_everything(db: Any, tenant_id: UUID) -> int:
    """Ask about values on record that have no check of the number now in them.
    Off unless the setting is on; how many asks were started."""
    if not resolve(db, CHECK_ALL, tenant_id=tenant_id):
        return 0
    left = resolve(db, CHECK_ALL_PER_RUN, tenant_id=tenant_id)
    moment, started = datetime.now(UTC), 0
    for source in declared_sources():
        if _serving(db, tenant_id, source.capability_id) is None:
            continue
        # A person's consent is never assumed for them.
        if needs_consent(db, tenant_id, source.capability_id):
            continue
        after = ""
        while started < left:
            rows = source.rows(db, tenant_id, after, 200)
            if not rows:
                break
            after = rows[-1].record_id
            for row in rows:
                subject = Subject(source.record_type, row.record_id, source.field)
                if started >= left or not _due(
                    check_of(
                        db,
                        tenant_id=tenant_id,
                        capability_id=source.capability_id,
                        subject=subject,
                        number=row.number,
                        bank_code=row.bank_code,
                    ),
                    moment,
                ):
                    continue
                try:
                    ask(
                        db,
                        tenant_id=tenant_id,
                        capability_id=source.capability_id,
                        subject=subject,
                        number=row.number,
                        bank_code=row.bank_code,
                        expected_name=row.expected_name,
                        asked_by=SCHEDULE,
                    )
                except CheckRefused:
                    continue  # a value that is no number stays unchecked
                started += 1
    return started


def declared_sources() -> tuple[CheckSource, ...]:
    try:
        entries = active_contributions(SOURCE_POINT)
    except ContributionError:
        return ()
    return tuple(entry for entry in entries if isinstance(entry, CheckSource))


class _Store:
    """`dotmac-app-key`: waiting questions move to the active key, or are
    closed. The history stays."""

    def rewrite(self, connection: Any, active_key_id: str) -> int:
        table = TenantValueCheck
        if not _installed(connection):
            return 0
        rows = connection.execute(
            sa.select(table.id, table.tenant_id, table.sealed_value).where(
                table.sealed_value.not_like(f"{SEALED_PREFIX}{active_key_id}:%")
            )
        ).all()
        moved = 0
        for row in rows:
            context = _context(row.tenant_id, row.id)
            try:
                sealed = seal_secret(open_secret(row.sealed_value, context), context)
            except SealedValueError:
                continue
            moved += connection.execute(
                sa.update(table)
                .where(table.id == row.id, table.sealed_value == row.sealed_value)
                .values(sealed_value=sealed)
            ).rowcount
        return moved

    def discard(self, connection: Any, key_ids: Sequence[str] | None) -> int:
        table = TenantValueCheck
        if not _installed(connection) or key_ids == []:
            return 0
        statement = (
            sa.update(table)
            .where(table.sealed_value.is_not(None))
            .values(sealed_value=None, status=NOT_CHECKED, code="keys_unavailable")
        )
        if key_ids is not None:
            statement = statement.where(
                sa.or_(
                    *(table.sealed_value.like(f"{SEALED_PREFIX}{k}:%") for k in key_ids)
                )
            )
        return int(connection.execute(statement).rowcount)


def _installed(connection: Any) -> bool:
    mapped = connection.get_execution_options().get("schema_translate_map", {})
    return sa.inspect(connection).has_table(
        TenantValueCheck.__tablename__, schema=mapped.get(SCHEMA, SCHEMA)
    )


register_sealed_store(_Store())


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        TenantValueCheck,
        "installation_id",
        reference(
            "Connection",
            why="The connection the value was checked by.",
        ),
    ),
    (
        TenantValueCheck,
        "asked_by",
        reference(
            "Asked by",
            why=(
                "Who asked for the check, or the schedule's own mark; one asker's "
                "checks are counted."
            ),
        ),
    ),
    (
        TenantValueCheck,
        "confirmed_by",
        reference(
            "Confirmed by",
            why="Who confirmed the result.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "outcome_of",
    "declared_sources",
    "check_everything",
    "SOURCE_POINT",
    "SOURCE_EXTENSION_POINT",
    "CheckSource",
    "CheckRow",
    "CHECK_ALL_PER_RUN",
    "CHECK_ALL",
    "ANSWERED",
    "ANSWERERS",
    "CONSENT_REQUIRED",
    "Consent",
    "DIFFERS",
    "FITS",
    "NOT_CHECKED",
    "NOT_FOUND",
    "PER_PERSON_PER_HOUR",
    "STATUSES",
    "TASK",
    "WAITING",
    "CheckRefused",
    "Question",
    "Subject",
    "TenantValueCheck",
    "ask",
    "ask_list",
    "check_of",
    "checks_of",
    "confirm",
    "expire_waiting",
    "fingerprint",
    "finish",
    "give_up",
    "latest_list",
    "names_fit",
    "needs_consent",
    "providers",
    "set_answers",
    "take",
]
