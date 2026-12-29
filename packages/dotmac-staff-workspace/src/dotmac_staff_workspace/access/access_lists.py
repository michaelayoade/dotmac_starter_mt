"""API keys, portal access and the roles' second-step rule, as the shared lists.

A press that gives access asks the person's own code (``confirm_self``); one that
takes it away never does, so that a door can be shut at once. A new key and an
enrolment code are shown once. Every change is the service's own command, so
what it refuses is refused here too.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from dotmac_kernel import portal_auth, second_factor, sessions
from dotmac_kernel.lists import (
    ActionField,
    ActionSpec,
    ListContext,
    ListSpec,
    SaidRefusal,
    VersionSpec,
)
from dotmac_kernel.machine_auth import (
    CONNECTION_KEY_APPLICATION,
    PERSON_KEY_APPLICATION,
    key_rights,
    machine_keys_ready,
)
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.page_addresses import sign_in_address, sign_in_pages
from dotmac_kernel.record_actions import ShownOnce, give, give_if_shown
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.waiting import FREE, MyTeam, WorkItem, WorkRows
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

from dotmac_staff_workspace.access import people, service
from dotmac_staff_workspace.access.users_list import (
    MANAGE,
    _person,
    _said,
    _who,
)

KEYS: Final = "access_admin.api_keys"
KEYS_ROUTE: Final = "keys"
KEYS_PATH: Final = "/keys"
PORTAL: Final = "access_admin.portal_access"
PORTAL_ROUTE: Final = "portal"
PORTAL_PATH: Final = "/portal"
STEP: Final = "access_admin.second_step_rules"
STEP_ROUTE: Final = "second_step"
STEP_PATH: Final = "/second-step"
ROLES_READ: Final = "access_admin.roles.read"
ROLES_MANAGE: Final = "access_admin.roles.manage"
KEYS_PATH_WHOLE: Final = "/admin/access/keys"
_TO_RENEW: Final = "access_admin.connection_keys_to_renew"
_FOR_CONNECTION: Final = " (for a connection)"
_NAMES_NONE: Final = "Names no application"
_NO_CONNECTION: Final = " · No connection"
_NO_ADDRESS: Final = "Set this app's address on the Health screen first"
_STEP_WORDS: Final = {"": "Default", "required": "Required", "off": "Off"}


def sign_in(ctx: ListContext, who: str) -> str:
    """The whole address of that sign-in page; nothing goes out without it."""
    address = sign_in_address(ctx.db, ctx.tenant_id, who)
    if not address:
        raise SaidRefusal(_NO_ADDRESS)
    return address


class _Held:
    """A short list made in one read; a row's ``id`` is its record."""

    #: The words a search looks in.
    searched: tuple[str, ...] = ()

    def _all(self, ctx: ListContext) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _found(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        rows = self._all(ctx)
        needle = (getattr(query, "search", "") or "").strip().casefold()
        if needle:
            rows = [
                row
                for row in rows
                if any(needle in str(row[key]).casefold() for key in self.searched)
            ]
        by = getattr(query, "sort_by", None)
        if by and rows and by in rows[0]:
            rows.sort(
                key=lambda row: str(row[by]).casefold(),
                reverse=getattr(query, "sort_dir", "asc") == "desc",
            )
        return rows

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        found = self._found(ctx, query)
        return found[query.offset : query.offset + query.per_page]

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._found(ctx, query)[:limit]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._found(ctx, query))

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        wanted = set(ids)
        return {row["id"]: row for row in self._all(ctx) if row["id"] in wanted}


def _version(reader: _Held, of: Callable[[Mapping[str, Any]], str]) -> VersionSpec:
    def read(ctx: ListContext, record_id: str) -> str | None:
        found = reader.records(ctx, [record_id]).get(record_id)
        return None if found is None else of(found)

    return VersionSpec(of=of, read=read)


class KeysReader(_Held):
    searched = ("name", "maker", "application")

    def _all(self, ctx: ListContext) -> list[dict[str, Any]]:
        tenant, _ = _who(ctx)
        rows = []
        in_use = {key.id for key in people.connection_keys_in_use(ctx.db, tenant.id)}
        declared = key_rights()
        connected: dict[str, str] | None = None
        for key, maker in people.list_keys(ctx.db, tenant):
            ends = None if key.expires_at is None else sessions.aware(key.expires_at)
            withdrawn = key.revoked_at is not None
            over = ends is not None and ends <= datetime.now(UTC)
            named = key.for_application or ""
            if named:
                if connected is None:
                    connected = people.other_applications(ctx.db, tenant.id)
                if named not in connected:
                    named += _NO_CONNECTION
            elif key.source_application == CONNECTION_KEY_APPLICATION or (
                key.source_application == PERSON_KEY_APPLICATION
                and any(
                    declared[code].apart
                    for code in key.scopes or ()
                    if code in declared
                )
            ):
                named = _NAMES_NONE
            rows.append(
                {
                    "id": str(key.id),
                    "name": key.label + _FOR_CONNECTION
                    if key.source_application == CONNECTION_KEY_APPLICATION
                    else key.label,
                    "application": named,
                    "rights": ", ".join(key.scopes or ()),
                    "maker": maker,
                    "maker_left": "Maker left"
                    if key.id in in_use
                    and people.maker_left(ctx.db, tenant.id, key.made_by_party_id)
                    else "",
                    "renewable": people.renewable(key),
                    "ends": ""
                    if ends is None or withdrawn
                    else ends.date().isoformat(),
                    "status": "Withdrawn"
                    if withdrawn
                    else "Ended"
                    if over
                    else "In use",
                    "withdrawn": withdrawn,
                    "working": not (withdrawn or over),
                }
            )
        return rows


def _to_renew(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """A connection key whose maker left still reads: somebody who may make one
    renews it. Nothing ends by itself, so the other app does not stop."""
    if view != FREE:
        return []
    return [
        WorkItem(
            source=_TO_RENEW,
            record_id=str(key.id),
            title=f"Renew the key {key.label}",
            kind=T("access_admin.work.key_to_renew", "Connection key"),
            held=FREE,
            href=KEYS_PATH_WHOLE,
            since=sessions.aware(key.created_at),
            first=True,
        )
        for key in people.connection_keys_in_use(ctx.db, ctx.tenant_id)
        if people.maker_left(ctx.db, ctx.tenant_id, key.made_by_party_id)
    ]


KEYS_TO_RENEW: Final = WorkRows(_TO_RENEW, rows=_to_renew, right=people.CONNECTION_KEYS)


def _note(double: bool, asked: str) -> str:
    said = ["On no record; another person has this address."] if double else []
    if asked:
        said.append(f"Waiting for {asked} to confirm.")
    return " ".join(said)


class PortalReader(_Held):
    searched = ("person", "address")

    def _all(self, ctx: ListContext) -> list[dict[str, Any]]:
        tenant, _ = _who(ctx)
        doubles = people.second_people(ctx.db, tenant)
        waiting = people.waiting_addresses(ctx.db, tenant)
        rows = [
            {
                "id": str(access.id),
                "person": party.display_name,
                "address": access.email,
                "audience": access.audience,
                "status": "Active" if access.is_active else "Withdrawn",
                "active": access.is_active,
                "note": _note(
                    access.id in doubles,
                    waiting.get((party.id, access.audience), ""),
                ),
                "asked": waiting.pop((party.id, access.audience), "") != "",
            }
            for access, party in people.portal_accesses(ctx.db, tenant)
        ]
        # asked for an invitation, no sign-in yet
        return rows + [
            {
                "id": f"{party_id}:{audience}",
                "person": name,
                "address": address,
                "audience": audience,
                "status": "Waiting",
                "active": False,
                "pending": True,
                "asked": True,
                "note": f"Waiting for {address} to confirm.",
            }
            for party_id, name, audience, address in people.named(
                ctx.db, tenant, waiting
            )
        ]


class StepReader(_Held):
    searched = ("role",)

    def _all(self, ctx: ListContext) -> list[dict[str, Any]]:
        tenant, _ = _who(ctx)
        rules = second_factor.role_rules(ctx.db, tenant.id)
        return [
            {
                "id": role.slug,
                "role": role.slug,
                "rule": _STEP_WORDS[rules.get(role.slug) or ""],
                "held": rules.get(role.slug) or "default",
            }
            for role in service.list_roles(ctx.db, tenant)
            if not role.retired
        ]


def _rights_to_give(ctx: ListContext) -> list[Suggestion]:
    tenant, actor = _who(ctx)
    declared = key_rights()
    found = []
    for code in people.grantable_codes(ctx.db, tenant, actor):
        lists = declared[code].lists if code in declared else ()
        label = f"{code} (list: {', '.join(lists)})" if lists else code
        found.append(Suggestion(code, label))
    return found


def _applications(ctx: ListContext) -> list[tuple[str, str]]:
    """The connected applications a key may be made for."""
    said = people.other_applications(ctx.db, ctx.tenant_id)
    return [(name, name) for name, why in sorted(said.items()) if not why]


def _make_key(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> str:
    tenant, actor = _who(ctx)
    try:
        codes = [str(one) for one in json.loads(values.get("rights") or "[]")]
        days = int(values.get("days") or "0")
    except (ValueError, TypeError):
        raise SaidRefusal("Choose the rights and the days") from None
    secret = _said(
        lambda: people.make_key(
            ctx.db,
            tenant,
            actor,
            name=str(values.get("name") or ""),
            codes=codes,
            days=days,
            for_connection=values.get("for_connection") == "1",
            application=str(values.get("application") or ""),
        )
    )
    give("make_key", lambda: ShownOnce("New key", secret))
    return ""


def _renew_key(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    key = _person(record_id)
    end_now = values.get("end_now") == "1"
    secret = _said(
        lambda: people.renew_key(ctx.db, tenant, actor, key, end_now=end_now)
    )
    give("renew_key", lambda: ShownOnce("New key", secret))


def _revoke_key(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    key = _person(record_id)
    too = values.get("replaced_too") == "1"
    _said(lambda: people.revoke_key(ctx.db, tenant, actor, key, replaced_too=too))


def _portals(ctx: ListContext) -> list[tuple[str, str]]:
    """The portals this application has a sign-in page for."""
    here = sign_in_pages()
    return [(who, who) for who in portal_auth.PORTAL_AUDIENCES if who in here]


def _invite(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> str:
    tenant, actor = _who(ctx)
    audience = str(values.get("audience") or "")
    if audience not in {who for who, _ in _portals(ctx)}:
        raise SaidRefusal("No such portal")
    address = sign_in(ctx, audience)
    chosen = str(values.get("person") or "").strip()
    try:
        _said(
            lambda: people.invite_to_portal(
                ctx.db,
                tenant,
                actor,
                audience=audience,
                email=str(values.get("email") or ""),
                sign_in_url=address,
                party_id=_person(chosen) if chosen else None,
            )
        )
    except people.SeveralPeople as several:
        raise SaidRefusal(
            "Several people have this address. Choose one under Person: "
            + ", ".join(name for _, name in several.choices)
        ) from None
    return ""


_NO_LINK: Final = (
    "The address is changed. The portal is shut, so no link was mailed: once it "
    "is open, invite them again to send one"
)


def _portal_address(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    access = _person(record_id)
    found = ctx.db.get(PortalAccess, access)
    if found is None or found.tenant_id != ctx.tenant_id:
        raise SaidRefusal("Access not found")
    address = sign_in(ctx, found.audience)
    held_back = _said(
        lambda: people.change_portal_address(
            ctx.db,
            tenant,
            actor,
            access,
            email=str(values.get("new_email") or ""),
            sign_in_url=address,
        )
    )
    if held_back:
        give_if_shown("portal_address", "No link sent", _NO_LINK)


def _take_back(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    party, _, audience = record_id.partition(":")
    if not audience:  # a sign-in's own row
        found = ctx.db.get(PortalAccess, _person(record_id))
        if found is None or found.tenant_id != ctx.tenant_id:
            raise SaidRefusal("Access not found")
        party, audience = str(found.party_id), found.audience
    person = _person(party)
    _said(lambda: people.take_back_question(ctx.db, tenant, actor, person, audience))


def _withdraw(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    access = _person(record_id)
    _said(lambda: people.withdraw_portal_access(ctx.db, tenant, actor, access))


def _portal_code(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    access = _person(record_id)
    code = _said(lambda: people.portal_enrolment_code(ctx.db, tenant, actor, access))
    give("enrolment_code", lambda: ShownOnce("Enrolment code", code))


def _portal_reset(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    access = _person(record_id)
    _said(lambda: people.reset_portal_second_step(ctx.db, tenant, actor, access))


def _set_step(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    rule = str(values.get("rule") or "")
    _said(
        lambda: service.set_second_step_rule(
            ctx.db,
            tenant,
            actor,
            slug=record_id,
            rule=None if rule == "default" else rule,
        )
    )


def _column(key: str, label: str, **how: Any) -> ColumnSpec:
    return ColumnSpec(key, T(f"access_admin.col.{key}", label), True, **how)


def _field(name: str, label: str, **how: Any) -> ActionField:
    return ActionField(name, T(f"access_admin.field.{name}", label), **how)


def _press(
    code: str, label: str, command: Any, right: str = MANAGE, **how: Any
) -> ActionSpec:
    return ActionSpec(
        code, T(f"access_admin.action.{code}", label), right, command, **how
    )


def _gives(
    code: str, label: str, command: Any, right: str = MANAGE, **how: Any
) -> ActionSpec:
    """A press that gives somebody access: it asks the person's own code."""
    return _press(code, label, command, right, confirm_self=True, **how)


def _keys_possible(ctx: Any) -> bool:
    return machine_keys_ready()


def _effect(code: str, words: str) -> T:
    return T(f"access_admin.action.{code}.effect", words)


def _catalogue(code: str, *columns: ColumnSpec) -> ColumnCatalogueSpec:
    return ColumnCatalogueSpec(
        code,
        columns,
        default_sort=columns[0].key,
        page_size=25,
        page_sizes=(25, 50, 100),
    )


KEYS_CATALOGUE = _catalogue(
    KEYS,
    _column("name", "Name", sortable=True, priority=1),
    _column("rights", "Rights", priority=3),
    _column("application", "Application", priority=2),
    _column("maker", "Made by", priority=2),
    _column("maker_left", "Renew", kind="status", priority=1),
    _column("ends", "Ends", sortable=True, priority=2),
    _column("status", "Status", priority=1),
)
PORTAL_CATALOGUE = _catalogue(
    PORTAL,
    _column("person", "Person", sortable=True, priority=1),
    _column("address", "Email", sortable=True, priority=2),
    _column("audience", "Portal", sortable=True, priority=2),
    _column("status", "Status", priority=1),
    _column("note", "Note", priority=3),
)
STEP_CATALOGUE = _catalogue(
    STEP,
    _column("role", "Role", sortable=True, priority=1),
    _column("rule", "Second step", priority=1),
)

_KEYS_READER = KeysReader()
_PORTAL_READER = PortalReader()
_STEP_READER = StepReader()

KEYS_LIST = ListSpec(
    code=KEYS,
    title=T("access_admin.list.api_keys", "API keys"),
    route=KEYS_ROUTE,
    read=MANAGE,
    columns=KEYS,
    reader=_KEYS_READER,
    version=_version(_KEYS_READER, lambda row: f"{row['status']}|{row['name']}"),
    actions=(
        _gives(
            "make_key",
            "Make key",
            _make_key,
            on="list",
            when=_keys_possible,
            shows_once=True,
            fields=(
                _field("name", "Name", required=True, max_length=120),
                _field("days", "Days", kind="number", required=True, min_value=1),
                _field("rights", "Rights", kind="textarea", required=True),
                _field(
                    "for_connection",
                    "For a connection between two apps",
                    kind="checkbox",
                    help=T(
                        "access_admin.field.for_connection.help",
                        "Only reads, and does not end when you leave.",
                    ),
                ),
                _field(
                    "application",
                    "Application",
                    kind="select",
                    options=_applications,
                    help=T(
                        "access_admin.field.application.help",
                        "A connected application. One named at two addresses, or "
                        "with more than 64 characters, is not offered.",
                    ),
                ),
            ),
            ticks=(("rights", _rights_to_give),),
        ),
        _gives(
            "renew_key",
            "Renew",
            _renew_key,
            shows_once=True,
            when=_keys_possible,
            applies_to=lambda row: row["working"] and row["renewable"],
            fields=(_field("end_now", "The old one ends now", kind="checkbox"),),
        ),
        _press(
            "revoke_key",
            "Withdraw",
            _revoke_key,
            tone="negative",
            confirm=_effect("revoke_key", "Whatever uses this key stops working."),
            applies_to=lambda row: not row["withdrawn"],
            fields=(
                _field("replaced_too", "And the one it replaced", kind="checkbox"),
            ),
        ),
    ),
)

PORTAL_LIST = ListSpec(
    code=PORTAL,
    title=T("access_admin.list.portal_access", "Portal sign-ins"),
    route=PORTAL_ROUTE,
    read=MANAGE,
    columns=PORTAL,
    reader=_PORTAL_READER,
    version=_version(_PORTAL_READER, lambda row: str(row["status"])),
    actions=(
        _gives(
            "invite",
            "Invite",
            _invite,
            on="list",
            shows_once=True,
            confirm=_effect(
                "invite",
                "An address they have not confirmed is asked first, with their "
                "number: give it by phone if they have no invoice yet. A withdrawn "
                "sign-in is opened again.",
            ),
            fields=(
                _field("email", "Email", kind="email", required=True),
                _field(
                    "person",
                    "Person, where several have this address",
                    kind="record",
                    record="party",
                ),
                _field(
                    "audience",
                    "Portal",
                    kind="select",
                    options=_portals,
                    required=True,
                ),
            ),
        ),
        _gives(
            "portal_address",
            "Change sign-in address",
            _portal_address,
            confirm=_effect(
                "portal_address",
                "The new address is sent a link; the old one is told. An address "
                "they have not confirmed is asked first, and nothing changes until "
                "they do, with their number (give it by phone if they have no "
                "invoice yet). A withdrawn sign-in is opened again. While the portal "
                "is shut no link is sent.",
            ),
            applies_to=lambda row: not row.get("pending"),
            shows_once=True,
            fields=(_field("new_email", "New email", kind="email", required=True),),
        ),
        _gives(
            "portal_code",
            "Make enrolment code",
            _portal_code,
            shows_once=True,
            applies_to=lambda row: row["active"],
        ),
        _gives(
            "portal_reset",
            "Reset second step",
            _portal_reset,
            confirm=_effect(
                "portal_reset", "Their second step is removed and sessions end."
            ),
            applies_to=lambda row: row["active"],
        ),
        _press(
            "take_back_question",
            "Take back the question",
            _take_back,
            confirm=_effect(
                "take_back_question", "The link sent to that address stops working."
            ),
            applies_to=lambda row: row["asked"],
        ),
        _press(
            "withdraw",
            "Withdraw",
            _withdraw,
            tone="negative",
            confirm=_effect("withdraw", "They can no longer sign in to this portal."),
            applies_to=lambda row: row["active"],
        ),
    ),
)

STEP_LIST = ListSpec(
    code=STEP,
    title=T("access_admin.list.second_step", "Second sign-in step"),
    route=STEP_ROUTE,
    read=ROLES_READ,
    columns=STEP,
    reader=_STEP_READER,
    version=_version(_STEP_READER, lambda row: str(row["held"])),
    actions=(
        _gives(
            "set_second_step",
            "Change",
            _set_step,
            ROLES_MANAGE,
            fields=(
                _field(
                    "rule",
                    "Second step",
                    kind="select",
                    required=True,
                    options=tuple(
                        (
                            value or "default",
                            T(f"access_admin.step.{value or 'default'}", word),
                        )
                        for value, word in _STEP_WORDS.items()
                    ),
                ),
            ),
            initial=lambda ctx, row: {"rule": row["held"]},
        ),
    ),
)

LISTS: Final = (KEYS_LIST, PORTAL_LIST, STEP_LIST)
CATALOGUES: Final = (KEYS_CATALOGUE, PORTAL_CATALOGUE, STEP_CATALOGUE)

__all__ = [
    "CATALOGUES",
    "KEYS_LIST",
    "KEYS_PATH",
    "KEYS_ROUTE",
    "LISTS",
    "PORTAL_LIST",
    "PORTAL_PATH",
    "PORTAL_ROUTE",
    "STEP_LIST",
    "STEP_PATH",
    "STEP_ROUTE",
    "sign_in",
]
