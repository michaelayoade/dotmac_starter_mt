"""A link to one record for somebody without an account.

A module declares a purpose (``ModuleManifest.link_purposes``) and makes a link
with `make_link`. With a code (the rule) the link alone shows nothing: a code
goes to the address the app already held for the record, and the right code
opens that one record for a short time. It signs nobody in: no person, no
rights. Without a code (``code=False``) the link shows at once, and the start
allows that only for fields that say nothing about a person.

Only hashes are stored. The link's value is in the address fragment, so no web
server logs it. Nothing here commits. It proves control of an address, no more.
The pages are in `access_link_web`.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import asking_for_a_visit
from dotmac_kernel.commands import Ground
from dotmac_kernel.contributions import CommandGround
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.display import load_display
from dotmac_kernel.display import said as said_value
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.models import AccessLink, Party, Tenant
from dotmac_kernel.outside_switches import link_open
from dotmac_kernel.security import hash_token
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText

logger = logging.getLogger(__name__)

PATH: Final = "/link"
_CATEGORY: Final = "account.access"
_ACTOR: Final = "kernel.access_links"
_NOT_OFFERED: Final = LocalizedText("access_link.not_offered", "That is not offered.")


def _number(
    key: str, default: int, least: int, most: int, words: str
) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain.auth,
        key=key,
        value_type=SettingValueType.integer,
        default=default,
        min_value=least,
        max_value=most,
        label=words,
        description=words,
    )


CODE_MINUTES = _number(
    "access_link_code_minutes", 10, 2, 60, "A code for a link lasts (minutes)"
)
CODE_TRIES = _number("access_link_code_tries", 5, 1, 10, "Wrong tries for one code")
CODES_AN_HOUR = _number(
    "access_link_codes_an_hour", 3, 1, 10, "Codes sent for one link in an hour"
)
WRONG_IN_ALL = _number(
    "access_link_wrong_in_all", 10, 3, 50, "Wrong tries after which a link ends"
)
ADDRESS_KEPT = _number(
    "access_link_address_days",
    90,
    1,
    3650,
    "The address of an ended link is kept (days)",
)
SESSION_MINUTES = _number(
    "access_link_session_minutes", 30, 5, 240, "An opened link stays open (minutes)"
)
SETTINGS: Final = (
    CODE_MINUTES,
    CODE_TRIES,
    CODES_AN_HOUR,
    WRONG_IN_ALL,
    SESSION_MINUTES,
    ADDRESS_KEPT,
)


@dataclass(frozen=True, slots=True)
class HeldAddress:
    """An e-mail address the app holds for a record, and since when it has held
    it. For anything personal the module gives only an address the person
    confirmed themselves and that nobody else has changed since."""

    address: str
    since: datetime


@dataclass(frozen=True, slots=True)
class LinkDone:
    message: LocalizedText
    #: Where the visitor goes on to, for a hand-over to a provider: an https
    #: address, given to them as a link to press.
    go_to: str = ""
    #: The page stays, with its button, under the message (without a code only).
    again: bool = False
    #: The delivery that answered ``go_to``, where there is one.
    delivery_id: UUID | None = None


class LinkRefused(Exception):
    """What a purpose's act refuses, in words the visitor reads."""

    def __init__(self, message: LocalizedText) -> None:
        super().__init__(message.default)
        self.words = message


class LinkError(RuntimeError):
    """A link that isn't made, or a purpose the start refuses."""


#: The ground a command lists so that a coded link's act may run it.
GROUND: Final = "access_link.visit"


@dataclass(frozen=True, slots=True)
class Visit:
    """The coded visit whose act is running."""

    link_id: UUID
    person_id: UUID
    purpose: str
    record_id: UUID

    @property
    def ground(self) -> Ground:
        return Ground(GROUND, self.link_id)


_VISIT_RUNNING: ContextVar[Visit | None] = ContextVar("dotmac_link_visit", default=None)


def visit() -> Visit | None:
    """For an act that runs as the record's person: who, and the ground."""
    return _VISIT_RUNNING.get()


@dataclass(frozen=True, slots=True)
class LinkAct:
    """The one thing a visitor can do. ``fields`` are ``(name, words, type)``
    with type ``text``, ``email`` or ``choice``; a choice offers what
    ``choices[name](db, tenant_id, record_id)`` says now, as ``(value, words)``.

    With ``person`` the act runs as the record's own person, on that record
    only, with no staff right: its ``commands`` list the ground `GROUND` and
    are run with `visit().ground`. The choice ends the link."""

    label: LocalizedText
    run: Callable[[Session, UUID, UUID, Mapping[str, str]], LinkDone]
    fields: tuple[tuple[str, LocalizedText, str], ...] = ()
    choices: (
        Mapping[str, Callable[[Session, UUID, UUID], Sequence[tuple[str, str]]]] | None
    ) = None
    person: Callable[[Session, UUID, UUID], UUID | None] | None = None
    #: The command names the visit may run.
    commands: tuple[str, ...] = ()
    #: ``(db, tenant_id, record_id)``: the choice is made. The page shows no
    #: form; a second press of the same form still reaches ``run``.
    over: Callable[[Session, UUID, UUID], bool] | None = None
    #: A line said above the button; "": nothing.
    note: Callable[[Session, UUID, UUID], str] | None = None
    #: For a choice that is offered no longer: these words, and the record is
    #: shown again as it stands now.
    changed: LocalizedText | None = None


@dataclass(frozen=True, slots=True)
class LinkPurpose:
    """``show`` and every callable take ``(db, tenant_id, record_id)`` and say
    ``None`` when the record may not be shown any more (paid, withdrawn, gone)."""

    #: ``<module>.<name>``.
    code: str
    title: LocalizedText
    #: The right to make and to take back such a link.
    right: str
    #: The record kind, and the only fields of it that are ever shown.
    kind: str
    fields: tuple[str, ...]
    show: Callable[[Session, UUID, UUID], Mapping[str, object] | None]
    code_asked: bool = True
    address_of: Callable[[Session, UUID, UUID], HeldAddress | None] | None = None
    #: A second fact asked with the code (a staff number). A small extra: it is
    #: no proof, colleagues know it.
    fact_of: Callable[[Session, UUID, UUID], str | Sequence[str] | None] | None = None
    #: The second fact is the proof and no company may switch the question off.
    fact_always: bool = False
    #: What the page calls that fact, to whoever holds a link of this purpose.
    fact_words: LocalizedText | None = None
    #: How the setting that switches the question off names it.
    fact_label: str = ""
    #: The link's own reference also answers: whoever pressed tells it by
    #: phone, so nobody without a number is stuck. It is never mailed.
    reference_fact: bool = False
    act: LinkAct | None = None
    #: One other answer the visitor can give instead, a plain button: "this
    #: wasn't me". Only beside an act of a purpose without a code, and it ends
    #: the link like any act the owner ends.
    other: LinkAct | None = None
    #: The link's switch starts off (`outside_switches`); or it follows a
    #: setting that already decides it, or is always open (a right to stop).
    follows: SettingSpec[bool] | None = None
    always_open: bool = False
    #: Switched off: why no link is made, and what one already sent says in
    #: place of its act. Without ``when_closed`` a sent link is no longer open.
    closed_reason: str = "This kind of link is switched off in the settings."
    when_closed: Callable[[Session, UUID, UUID], str] | None = None
    #: ``name -> (words, read)``; ``read`` gives ``(bytes, media type)``.
    documents: (
        Mapping[
            str,
            tuple[
                LocalizedText,
                Callable[[Session, UUID, UUID], tuple[bytes, str] | None],
            ],
        ]
        | None
    ) = None
    #: How long a link lasts, and how long the address must have been held.
    #: ``address_hours`` is also the least a company can set: a purpose for
    #: payslips says 168 (seven days), and no setting goes under it.
    days: int = 7
    address_hours: int = 24
    #: A link that lasts hours instead of days.
    hours: int = 0
    #: The address typed in the enquiry behind the record, from the enquiry
    #: itself and never from a person's or company's record. Only with this is a
    #: coded link made by nobody, to that address, however new.
    enquiry_address: Callable[[Session, UUID, UUID], str | None] | None = None
    #: ``(db, tenant_id, record_id, address)``: the right code came back from
    #: ``address``, so whoever typed it reads that address. A purpose sets this
    #: only where its link reaches nobody but that address.
    proved: Callable[[Session, UUID, UUID, str], None] | None = None
    #: The module's own refusal of a number of days (or hours) a company saves
    #: for how long the link lasts: ``(db, tenant_id, value)`` raises
    #: ``ValueError`` with the reason.
    lasts_check: Callable[[Any, UUID | None, object], None] | None = None

    def __post_init__(self) -> None:
        where = f"link purpose {self.code!r}"
        if self.code.count(".") != 1 or not self.right or not self.kind:
            raise LinkError(f"{where}: <module>.<name>, a right and a record kind")
        if not self.fields:
            raise LinkError(f"{where}: name the fields it shows")
        if self.code_asked != (self.address_of is not None):
            raise LinkError(f"{where}: a code goes to address_of, and only then")
        if self.fact_of is not None and not self.code_asked:
            raise LinkError(f"{where}: a second fact is asked with a code")
        if self.fact_always and self.fact_of is None:
            raise LinkError(f"{where}: a fact always asked needs fact_of")
        if self.documents and not self.code_asked:
            raise LinkError(f"{where}: a file is read only after a code")
        act = self.act
        if act is not None:
            chosen = {name for name, _, type_ in act.fields if type_ == "choice"}
            if chosen != set(act.choices or {}):
                raise LinkError(f"{where}: each choice field, and only those")
            if (act.person is None) != (not act.commands):
                raise LinkError(f"{where}: a person and the commands, both or none")
            if (act.person is not None or chosen) and not self.code_asked:
                raise LinkError(f"{where}: a choice is made only after a code")
        other = self.other
        if other is not None:
            if act is None or self.code_asked:
                raise LinkError(f"{where}: another answer stands beside a press")
            if other.fields or other.person is not None or other.commands:
                raise LinkError(f"{where}: another answer is a plain button")
        if self.enquiry_address is not None and not self.code_asked:
            raise LinkError(f"{where}: an enquiry's link asks a code")
        if self.proved is not None and not self.code_asked:
            raise LinkError(f"{where}: only a code proves an address")
        register_specs(list(self.settings()))
        _DECLARED[self.code] = self

    def settings(self) -> tuple[SettingSpec[Any], ...]:
        """The company's choices for this purpose, for the module's page."""
        key = f"access_link_{self.code.replace('.', '_')}"
        name = self.title.default
        found: list[SettingSpec[Any]] = [
            _number(
                f"{key}_hours", self.hours, 1, 2160, f"{name}: a link lasts (hours)"
            )
            if self.hours
            else _number(
                f"{key}_days", self.days, 1, 90, f"{name}: a link lasts (days)"
            )
        ]
        found[0] = replace(found[0], write_check=self.lasts_check)
        if self.code_asked:
            found.append(
                _number(
                    f"{key}_address_hours",
                    self.address_hours,
                    self.address_hours,
                    24 * 90,
                    f"{name}: the address must have been held for (hours)",
                )
            )
        if self.fact_of is not None and not self.fact_always:
            words = f"{name}: {self.fact_label or 'ask the second fact with the code'}"
            found.append(
                SettingSpec(
                    domain=SettingDomain.auth,
                    key=f"{key}_fact",
                    value_type=SettingValueType.boolean,
                    default=True,
                    label=words,
                    description=words,
                )
            )
        return tuple(found)


_PURPOSES: dict[str, LinkPurpose] = {}
#: Every purpose this process imported, whether or not an app composes it.
_DECLARED: dict[str, LinkPurpose] = {}


def settings_of_uncomposed(manifests: Iterable[Any]) -> frozenset[tuple[str, str]]:
    """The settings of link purposes whose module this app does not compose:
    importing its package registered them, and they are not this app's to place."""
    composed = {getattr(m, "code", None) for m in manifests}
    return frozenset(
        (str(spec.domain), spec.key)
        for code, purpose in _DECLARED.items()
        if code.partition(".")[0] not in composed
        for spec in purpose.settings()
    )


def _records(kind_code: str) -> Any:
    """The data of a purpose's records: of a doctype by its name, else the
    declared data of that code (a module's own list of records)."""
    from dotmac_kernel.datasets import installed_record
    from dotmac_kernel.doctype import kind_named
    from dotmac_kernel.doctype_resource import _data_code

    kind = kind_named(kind_code)
    return installed_record(_data_code(kind[0]) if kind else kind_code)


def check_link_purposes(manifests: Iterable[Any]) -> None:
    """At start, after the kinds and data are installed: the purposes of the
    composed modules, or a refusal."""
    from dotmac_kernel.doctype import never_outward

    found: dict[str, LinkPurpose] = {}
    for module in manifests:
        for purpose in module.link_purposes:
            where = f"link purpose {purpose.code!r}"
            if purpose.code.partition(".")[0] != module.code or purpose.code in found:
                raise LinkError(f"{where}: once, under its own module's name")
            data = _records(purpose.kind)
            if data is None:
                raise LinkError(f"{where}: no records of the kind {purpose.kind!r}")
            columns = {column.name: column for column in data.columns}
            if unknown := [name for name in purpose.fields if name not in columns]:
                raise LinkError(f"{where}: no field {unknown} of {purpose.kind}")
            if not purpose.code_asked:
                private = [n for n in purpose.fields if columns[n].private]
                if private or never_outward(purpose.kind):
                    raise LinkError(
                        f"{where}: without a code nothing personal, secret or "
                        f"about staff's pay is shown {private}"
                    )
            found[purpose.code] = purpose
    _PURPOSES.clear()
    _PURPOSES.update(found)


def purpose_of(code: str) -> LinkPurpose | None:
    return _PURPOSES.get(code)


def labels_of(purpose: LinkPurpose) -> dict[str, str]:
    data = _records(purpose.kind)
    columns = {} if data is None else {c.name: c.label for c in data.columns}
    return {name: columns.get(name) or name for name in purpose.fields}


def _note(
    db: Session,
    link: AccessLink,
    what: str,
    *,
    client: str = "",
    person: UUID | None = None,
) -> None:
    write_audit_event(
        db,
        tenant_id=link.tenant_id,
        actor_type="user" if person else "service",
        actor_id=str(person) if person else _ACTOR,
        actor_party_id=person,
        action=f"access_link.{what}",
        entity_type="access_link",
        entity_id=str(link.id),
        details={
            "purpose": link.purpose,
            "record_id": str(link.record_id),
            "client_address": client,
        },
    )


def _mail(
    db: Session,
    tenant_id: UUID,
    *,
    key: str,
    address: str,
    subject: str,
    text: str,
    **secret: Any,
) -> None:
    """Queued on the messages road. A mail that can't be queued is logged without
    address or content and changes nothing a visitor sees."""
    try:
        with db.begin_nested():
            create_dispatch(
                db,
                tenant_id,
                idempotency_key=key,
                on_conflict="return_existing",
                channel="email" if "@" in address else "sms",
                category=_CATEGORY,
                address=address,
                subject=subject if "@" in address else None,
                text=text,
                template_provenance="kernel:access_link",
                **secret,
            )
    except Exception as error:  # the same words either way
        logger.error("access link mail not queued: %s", type(error).__name__)


def _may(db: Session, tenant_id: UUID, person_id: UUID, right: str) -> bool:
    from dotmac_kernel.deps import authorize_party

    tenant, party = db.get(Tenant, tenant_id), db.get(Party, person_id)
    if tenant is None or party is None or party.tenant_id != tenant_id:
        return False
    return authorize_party(db, tenant=tenant, party=party, code=right)


def _asks_fact(db: Session, tenant_id: UUID, said: LinkPurpose) -> bool:
    if said.fact_always:
        return True
    return bool(resolve(db, said.settings()[-1], tenant_id=tenant_id))


def _facts(
    db: Session, tenant_id: UUID, said: LinkPurpose, record_id: UUID
) -> list[str]:
    """What may be typed: the record's number, or any one of several."""
    assert said.fact_of is not None
    held = said.fact_of(db, tenant_id, record_id)
    many = [held] if isinstance(held, str) else list(held or ())
    return [one.strip().casefold() for one in many if one and one.strip()]


def reference_of(link_id: UUID) -> str:
    """From the link's id, which neither the mail nor the page carries."""
    return link_id.hex[:8].upper()


def live_reference(
    db: Session, *, tenant_id: UUID, purpose: str, record_id: UUID
) -> str:
    """The reference of the newest open link of this record, "" where none."""
    for link in links_of(db, tenant_id=tenant_id, purpose=purpose, record_id=record_id):
        if link.ended_at is None:
            return reference_of(link.id)
    return ""


def make_link(
    db: Session,
    *,
    tenant_id: UUID,
    purpose: str,
    record_id: UUID,
    by: UUID | None,
) -> str:
    """The path and fragment of a new link; the caller puts the organisation's
    address before it. ``by`` needs the purpose's right; a link with a code is
    always made by a person. The caller has checked that they may see this
    record."""
    said = _PURPOSES.get(purpose)
    if said is None:
        raise LinkError(f"no link purpose {purpose!r} is composed")
    if not link_open(db, tenant_id, said):
        raise LinkError(said.closed_reason)
    if by is None and said.code_asked and said.enquiry_address is None:
        raise LinkError("a link with a code is made by a person")
    if by is not None and not _may(db, tenant_id, by, said.right):
        raise LinkError("not allowed to make this link")
    now = datetime.now(UTC)
    days_spec, *rest = said.settings()
    address = ""
    if by is None and said.enquiry_address is not None:
        address = (said.enquiry_address(db, tenant_id, record_id) or "").strip()
        if not address:
            raise LinkError("the enquiry holds no address")
    elif said.address_of is not None:
        held = said.address_of(db, tenant_id, record_id)
        hours = int(resolve(db, rest[0], tenant_id=tenant_id))
        if held is None or held.since > now - timedelta(hours=hours):
            raise LinkError("no address that may be used is held for this record")
        address = held.address
    # no code could ever fit it, so it is not made
    if (
        said.fact_of is not None
        and not said.reference_fact
        and _asks_fact(db, tenant_id, said)
        and not _facts(db, tenant_id, said, record_id)
    ):
        raise LinkError(
            "The second fact asked with the code is not on record for this person."
            " Record it first, or switch the question off."
        )
    token = secrets.token_urlsafe(32)
    link = AccessLink(
        id=uuid4(),
        tenant_id=tenant_id,
        purpose=purpose,
        record_id=record_id,
        address=address,
        token_hash=hash_token(token),
        made_by=by,
        ends_at=now
        + timedelta(
            **{
                "hours" if said.hours else "days": int(
                    resolve(db, days_spec, tenant_id=tenant_id)
                )
            }
        ),
    )
    db.add(link)
    db.flush()
    _note(db, link, "made", person=by)
    return f"{PATH if said.code_asked else PATH + '/show'}#{token}"


def forget_addresses(db: Session, tenant_id: UUID, now: datetime) -> int:
    """An ended link keeps its history, not the address: cleared after the days
    set. A link past its time counts as ended then. Run by the daily clean-up
    job (staff workspace); returns how many."""
    held = (AccessLink.tenant_id == tenant_id, AccessLink.address != "")
    if db.scalar(select(AccessLink.id).where(*held).limit(1)) is None:
        return 0
    before = now - timedelta(days=int(resolve(db, ADDRESS_KEPT, tenant_id=tenant_id)))
    links = db.scalars(
        select(AccessLink).where(
            *held, or_(AccessLink.ended_at < before, AccessLink.ends_at < before)
        )
    ).all()
    for link in links:
        link.address = ""
    db.flush()
    return len(links)


def links_of(
    db: Session, *, tenant_id: UUID, purpose: str, record_id: UUID
) -> list[AccessLink]:
    """For the record's page: every link made for it, newest first."""
    return list(
        db.scalars(
            select(AccessLink)
            .where(
                AccessLink.tenant_id == tenant_id,
                AccessLink.purpose == purpose,
                AccessLink.record_id == record_id,
            )
            .order_by(AccessLink.created_at.desc())
        )
    )


def _end(
    db: Session,
    link: AccessLink,
    reason: str,
    *,
    client: str = "",
    person: UUID | None = None,
) -> None:
    if link.ended_at is not None:
        return
    link.ended_at, link.ended_reason = datetime.now(UTC), reason
    link.code_hash = link.session_hash = link.browser_hash = None
    db.flush()
    _note(db, link, "ended", client=client, person=person)


def take_back(
    db: Session, *, tenant_id: UUID, link_id: UUID, by: UUID, asked: bool = False
) -> bool:
    """End one link; open visits end with their next request. ``asked``: the
    caller's own action has asked a right that covers this."""
    link = db.scalar(
        select(AccessLink)
        .where(AccessLink.tenant_id == tenant_id, AccessLink.id == link_id)
        .with_for_update()
    )
    said = None if link is None else _PURPOSES.get(link.purpose)
    if link is None or said is None:
        return False
    if not asked and not _may(db, tenant_id, by, said.right):
        return False
    _end(db, link, "taken_back", person=by)
    return True


def end_links(db: Session, *, tenant_id: UUID, purpose: str, record_id: UUID) -> None:
    """For the owning module, inside its own command: a paid or withdrawn record."""
    for link in links_of(db, tenant_id=tenant_id, purpose=purpose, record_id=record_id):
        _end(db, link, "record")


def _find(
    db: Session, tenant_id: UUID, column: Any, value: str, client: str
) -> tuple[AccessLink, LinkPurpose] | None:
    """The live link, its row locked, with the address it was made for still
    the record's; else ``None``."""
    link = db.scalar(
        select(AccessLink)
        .where(AccessLink.tenant_id == tenant_id, column == hash_token(value))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None or link.ended_at is not None or link.ends_at <= datetime.now(UTC):
        return None
    said = _PURPOSES.get(link.purpose)
    if said is None:
        return None
    if said.when_closed is None and not link_open(db, tenant_id, said):
        return None
    if said.address_of is not None:
        if link.made_by is None and said.enquiry_address is not None:
            now_held = said.enquiry_address(db, tenant_id, link.record_id)
        else:
            held = said.address_of(db, tenant_id, link.record_id)
            now_held = None if held is None else held.address
        if (now_held or "").strip().casefold() != link.address.casefold():
            _end(db, link, "address_changed", client=client)
            _mail(
                db,
                tenant_id,
                key=f"access-link-address:{link.id}",
                address=link.address,
                subject="A link no longer works",
                text="The e-mail address kept for you was changed. A link sent "
                "to this address no longer works.\n",
            )
            return None
    return link, said


def fact_words(db: Session, tenant_id: UUID, token: str) -> str:
    """By the purpose of the link alone, ended or not: it says nothing about the
    record. Empty for a link that never was."""
    link = db.scalar(
        select(AccessLink).where(
            AccessLink.tenant_id == tenant_id,
            AccessLink.token_hash == hash_token(token),
        )
    )
    said = None if link is None else _PURPOSES.get(link.purpose)
    return "" if said is None or said.fact_words is None else said.fact_words.default


def send_code(
    db: Session, *, tenant_id: UUID, token: str, browser: str, client: str
) -> None:
    """A new code to the held address, for this browser; the earlier one ends.
    Says nothing: the answer is the same whatever happened."""
    found = _find(db, tenant_id, AccessLink.token_hash, token, client)
    if found is None or not found[1].code_asked:
        return
    link, _ = found
    now = datetime.now(UTC)
    if link.codes_from is None or link.codes_from <= now - timedelta(hours=1):
        link.codes_from, link.codes_sent = now, 0
    if link.codes_sent >= int(resolve(db, CODES_AN_HOUR, tenant_id=tenant_id)):
        return
    code = f"{secrets.randbelow(10**6):06d}"
    link.codes_sent += 1
    link.code_hash = hash_token(f"{token}:{code}")
    link.code_tries = 0
    link.browser_hash = hash_token(browser)
    link.code_until = now + timedelta(
        minutes=int(resolve(db, CODE_MINUTES, tenant_id=tenant_id))
    )
    db.flush()
    _note(db, link, "code_sent", client=client)
    _mail(
        db,
        tenant_id,
        key=f"access-code:{link.id}:{link.code_hash[:32]}",
        address=link.address,
        subject="Your code",
        text="Your code: {secret}\n",
        secret=code,
        secret_until=link.code_until,
    )


def take_code(
    db: Session,
    *,
    tenant_id: UUID,
    token: str,
    browser: str,
    code: str,
    fact: str,
    client: str,
) -> str | None:
    """The value of a short visit for the right code, or ``None``: one answer,
    never which part was wrong."""
    found = _find(db, tenant_id, AccessLink.token_hash, token, client)
    if found is None:
        return None
    link, said = found
    now = datetime.now(UTC)
    if (
        link.code_hash is None
        or link.code_until is None
        or link.code_until <= now
        or not hmac.compare_digest(link.browser_hash or "", hash_token(browser))
    ):
        return None
    right = hmac.compare_digest(link.code_hash, hash_token(f"{token}:{code.strip()}"))
    if said.fact_of is not None and _asks_fact(db, tenant_id, said):
        held = _facts(db, tenant_id, said, link.record_id)
        if said.reference_fact:
            held.append(reference_of(link.id).casefold())
        if not held:  # nothing could be right, so nothing is counted as wrong
            return None
        typed = fact.strip().casefold().encode()
        fits = [hmac.compare_digest(one.encode(), typed) for one in held]
        right = any(fits) and right
    if not right:
        link.code_tries += 1
        link.wrong_total += 1
        if link.code_tries >= int(resolve(db, CODE_TRIES, tenant_id=tenant_id)):
            link.code_hash = None
        db.flush()
        _note(db, link, "code_refused", client=client)
        if link.wrong_total >= int(resolve(db, WRONG_IN_ALL, tenant_id=tenant_id)):
            _end(db, link, "wrong_tries", client=client)
            _tell_maker(db, link, said)
        return None
    visit = secrets.token_urlsafe(32)
    link.code_hash = link.browser_hash = None
    link.session_hash = hash_token(visit)
    link.session_until = now + timedelta(
        minutes=int(resolve(db, SESSION_MINUTES, tenant_id=tenant_id))
    )
    db.flush()
    _note(db, link, "used", client=client)
    if said.proved is not None:
        try:
            with db.begin_nested():
                said.proved(db, tenant_id, link.record_id, link.address)
        except Exception as error:  # the code was right: the visit stands
            logger.error("proved address not recorded: %s", type(error).__name__)
    return visit


def _tell_maker(db: Session, link: AccessLink, said: LinkPurpose) -> None:
    maker = db.get(Party, link.made_by) if link.made_by else None
    if maker is None or maker.tenant_id != link.tenant_id or not maker.email:
        return
    _mail(
        db,
        link.tenant_id,
        key=f"access-link-ended:{link.id}",
        address=maker.email,
        subject=f"A link you made has ended: {said.title.default}",
        text="Too many wrong tries were made with it. Make a new one if it is "
        "still needed.\n",
    )


@dataclass(frozen=True, slots=True)
class Opened:
    purpose: LinkPurpose
    record_id: UUID
    values: Mapping[str, object]
    #: What each choice field offers now.
    choices: Mapping[str, Sequence[tuple[str, str]]] | None = None
    over: bool = False
    note: str = ""
    #: Switched off with something to say instead of the act.
    closed: str = ""


def _opened(
    db: Session,
    tenant_id: UUID,
    value: str,
    *,
    visit: bool,
    client: str,
) -> tuple[AccessLink, Opened] | None:
    column = AccessLink.session_hash if visit else AccessLink.token_hash
    found = _find(db, tenant_id, column, value, client)
    if found is None:
        return None
    link, said = found
    if said.code_asked != visit:  # the link alone never opens a coded one
        return None
    if visit and (
        link.session_until is None or link.session_until <= datetime.now(UTC)
    ):
        return None
    values = said.show(db, tenant_id, link.record_id)
    if values is None:
        return None
    display = load_display(db, tenant_id)
    shown = {
        name: said_value(values[name], display)
        for name in said.fields
        if name in values
    }
    offered = {
        name: list(choose(db, tenant_id, link.record_id))
        for name, choose in ((said.act and said.act.choices) or {}).items()
    }
    act = said.act
    over = bool(act and act.over and act.over(db, tenant_id, link.record_id))
    note = (
        act.note(db, tenant_id, link.record_id) if act and act.note and not over else ""
    )
    closed = ""
    if said.when_closed is not None and not link_open(db, tenant_id, said):
        closed, offered = said.when_closed(db, tenant_id, link.record_id), {}
    return link, Opened(
        said, link.record_id, shown, offered, closed=closed, over=over, note=note
    )


def open_link(
    db: Session, *, tenant_id: UUID, value: str, visit: bool, client: str
) -> Opened | None:
    """What the visitor sees: with ``visit`` by the value of a visit, else by the
    link itself (purposes without a code only). Read on every request."""
    found = _opened(db, tenant_id, value, visit=visit, client=client)
    if found is None:
        return None
    _note(db, found[0], "opened", client=client)
    return found[1]


def act_on(
    db: Session,
    *,
    tenant_id: UUID,
    value: str,
    visit: bool,
    given: Mapping[str, str],
    client: str,
) -> tuple[Opened, LinkDone] | None:
    """The purpose's act, or the other answer given to it; `LinkRefused` passes
    through."""
    found = _opened(db, tenant_id, value, visit=visit, client=client)
    if found is None or found[1].purpose.act is None:
        return None
    link, opened = found
    if opened.closed:
        raise LinkRefused(LocalizedText("access_link.closed", opened.closed))
    act = opened.purpose.act
    if given.get("answer") == "other":
        act = opened.purpose.other
        if act is None:
            return None
    assert act is not None
    said = {name: given.get(name, "")[:320] for name, _, _ in act.fields}
    for name, offered in (opened.choices or {}).items():
        if said[name] not in {value for value, _ in offered}:
            raise LinkRefused(act.changed or _NOT_OFFERED)
    if act.person is None:
        done = act.run(db, tenant_id, link.record_id, said)
        _note(db, link, "acted", client=client)
        return opened, done
    person = act.person(db, tenant_id, link.record_id)
    if person is None:
        raise LinkRefused(_NOT_OFFERED)
    with _as_person(db, tenant_id, link, person):
        done = act.run(db, tenant_id, link.record_id, said)
        db.flush()
    _note(db, link, "acted", client=client, person=person)
    _end(db, link, "chosen", client=client)
    return opened, done


@contextmanager
def _as_person(
    db: Session, tenant_id: UUID, link: AccessLink, person_id: UUID
) -> Iterator[None]:
    """The session asks as this person, with no right of anybody's."""
    person = db.get(Party, person_id)
    if person is None or person.tenant_id != tenant_id:
        raise LinkRefused(_NOT_OFFERED)
    token = _VISIT_RUNNING.set(Visit(link.id, person_id, link.purpose, link.record_id))
    try:
        with asking_for_a_visit(db, person_id, tenant_id, person.display_name):
            yield
    finally:
        _VISIT_RUNNING.reset(token)


def _hold_link(db: Any, tenant_id: Any, run_id: Any) -> object:
    return db.scalar(
        select(AccessLink)
        .where(AccessLink.tenant_id == tenant_id, AccessLink.id == run_id)
        .with_for_update()
    )


def _check_link(
    db: Any,
    *,
    tenant_id: UUID,
    run_id: UUID,
    command: str,
    subject_id: str,
    content_digest: str,
    refused: str,
    acted_by: UUID | None,
    act_key: str,
) -> None:
    """Covers a command of the running visit's purpose, on its record, by its
    person; nothing else, and not after the visit."""
    running = _VISIT_RUNNING.get()
    link: Any = _hold_link(db, tenant_id, run_id)
    said = None if link is None else _PURPOSES.get(link.purpose)
    if (
        running is None
        or link is None
        or said is None
        or said.act is None
        or running.link_id != run_id
        or link.ended_at is not None
        or link.ends_at <= datetime.now(UTC)
        or command not in said.act.commands
        or subject_id != str(link.record_id)
        or acted_by != running.person_id
        or refused
    ):
        raise ForbiddenError("This link does not allow that.")


GROUND_PROOF: Final = CommandGround(GROUND, _check_link, _hold_link)


def document(
    db: Session, *, tenant_id: UUID, visit: str, name: str, client: str
) -> tuple[bytes, str] | None:
    """A file of the opened record, through the same visit."""
    found = _opened(db, tenant_id, visit, visit=True, client=client)
    entry = found and (found[1].purpose.documents or {}).get(name)
    if not found or not entry:
        return None
    content = entry[1](db, tenant_id, found[1].record_id)
    if content is not None:
        _note(db, found[0], "file_read", client=client)
    return content


__all__ = [
    "CODES_AN_HOUR",
    "CODE_MINUTES",
    "CODE_TRIES",
    "GROUND",
    "GROUND_PROOF",
    "PATH",
    "SESSION_MINUTES",
    "SETTINGS",
    "WRONG_IN_ALL",
    "HeldAddress",
    "LinkAct",
    "LinkDone",
    "LinkError",
    "LinkPurpose",
    "LinkRefused",
    "Opened",
    "Visit",
    "act_on",
    "check_link_purposes",
    "document",
    "end_links",
    "labels_of",
    "links_of",
    "make_link",
    "open_link",
    "purpose_of",
    "send_code",
    "settings_of_uncomposed",
    "take_back",
    "take_code",
    "visit",
    "live_reference",
    "reference_of",
]
