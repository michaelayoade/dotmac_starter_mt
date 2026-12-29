"""A role pack: which roles a company starts with and what each may do, shown
before it is applied, then applied in one save.

A pack names roles. Each holds whole levels of an area (the module that
declares the right) and single rights by name. A right that waits for a person
to decide stands apart with its proposed role, and is given only when chosen.

Applying a pack only ever adds. A right a role already has stays, however it
got there; one is taken only when it is named (``take``). No pack gives an
outsider's right, a right held by nobody, or anything to Super administrator,
which has every right already.

``preview`` changes nothing and returns a seal. ``apply`` works the same thing
out again under the company's access lock and refuses when it is not what was
shown. The caller commits.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_kernel import role_rights
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    loaded_modules,
)
from dotmac_kernel.models import PartyRoleGrant, Role, RoleRight
from dotmac_kernel.permissions import (
    LEVELS,
    SUPER_ROLE,
    PermissionCatalogue,
    active_permissions,
    level_of,
)
from dotmac_kernel.role_rights import STAFF_ROLE, RoleRightsRefusal

#: A pack names roles as the app does; no dots, so none looks like a right.
_SLUG = re.compile(r"[a-z][a-z0-9_]{0,62}")


class RolePackError(ValueError):
    """The pack does not fit the app it is meant for."""


@dataclass(frozen=True)
class PackRole:
    slug: str
    name: str
    areas: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    rights: tuple[str, ...] = ()
    without: tuple[str, ...] = ()


@dataclass(frozen=True)
class RolePack:
    code: str
    version: int
    roles: tuple[PackRole, ...]
    #: right -> the roles proposed to hold it. The place for a right held by
    #: nobody that somebody is proposed for: given only when chosen.
    waiting: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: two rights that one role should not both hold: warned, never stopped
    pairs: tuple[tuple[str, str], ...] = ()
    #: the level of a right whose module says none, for this pack
    levels: Mapping[str, str] = field(default_factory=dict)
    #: deliberately given to no role: by name, and by area and level
    nobody: tuple[str, ...] = ()
    nobody_areas: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: the rights a level may hand out, each decided by name. A right the pack
    #: names nowhere goes to nobody, is listed and holds the pack back
    by_level: tuple[str, ...] = ()


def read_pack(text: str) -> RolePack:
    """A pack from its data file (TOML)."""
    said = tomllib.loads(text)
    known = {"code", "version", "role", "waiting", "pairs", "levels", "by_level"}
    _only(said, known | {"nobody", "nobody_areas"}, "the pack")
    roles = []
    for entry in said.get("role", []):
        _only(entry, {"slug", "name", "areas", "rights", "without"}, "a role")
        roles.append(
            PackRole(
                slug=entry["slug"],
                name=entry["name"],
                areas={k: tuple(v) for k, v in entry.get("areas", {}).items()},
                rights=tuple(entry.get("rights", ())),
                without=tuple(entry.get("without", ())),
            )
        )
    levels: dict[str, str] = {}
    for area, by_level in said.get("levels", {}).items():
        for level, names in by_level.items():
            for name in names.split():
                # "=code": a right whose code doesn't start with its module
                code = name[1:] if name.startswith("=") else f"{area}.{name}"
                if levels.setdefault(code, level) != level:
                    raise RolePackError(f"{code}: two levels")
    return RolePack(
        code=said["code"],
        version=said["version"],
        roles=tuple(roles),
        waiting={
            code: (roles,) if isinstance(roles, str) else tuple(roles)
            for code, roles in said.get("waiting", {}).items()
        },
        pairs=tuple((a, b) for a, b in said.get("pairs", ())),
        levels=levels,
        nobody=tuple(said.get("nobody", ())),
        nobody_areas={k: tuple(v) for k, v in said.get("nobody_areas", {}).items()},
        by_level=tuple(said.get("by_level", ())),
    )


def _only(entry: Mapping[str, Any], known: set[str], what: str) -> None:
    # a misspelt "without" would give what it was meant to keep back
    if unknown := sorted(set(entry) - known):
        raise RolePackError(f"unknown words in {what}: {', '.join(unknown)}")


@dataclass(frozen=True)
class Placed:
    #: role -> the rights the pack gives it (stored), waiting ones not among them
    roles: Mapping[str, frozenset[str]]
    #: staff rights somebody holds by default that the pack puts nowhere
    unplaced: tuple[str, ...]
    #: words of the pack this app doesn't have: a module not here, or a mistake
    unknown: tuple[str, ...] = ()
    #: of the unplaced, those the pack names nowhere
    unnamed: tuple[str, ...] = ()
    #: every right the pack names somewhere
    named: frozenset[str] = frozenset()


def with_opened(catalogue: PermissionCatalogue, codes: Collection[str]) -> set[str]:
    """``codes`` and every right that holding one of them also gives."""
    held = set(codes)
    return held | {
        code
        for code in catalogue.codes()
        if not held.isdisjoint(catalogue.openers(code))
    }


def place(pack: RolePack, catalogue: PermissionCatalogue | None = None) -> Placed:
    """What the pack gives in this app. A right or area the app doesn't have is
    listed as unknown (the load check refuses that for the whole app);
    everything else that doesn't fit raises ``RolePackError``."""
    placed, wrong = _place(pack, catalogue or active_permissions())
    if wrong:
        raise RolePackError("; ".join(wrong))
    return placed


def _place(pack: RolePack, catalogue: PermissionCatalogue) -> tuple[Placed, list[str]]:
    """What the pack gives and what in it doesn't fit."""
    specs = {code: catalogue.require(code) for code in catalogue.codes()}
    # Outsiders' rights are never a pack's to give, and those that start with
    # no role never come by a level or an area.
    givable = {c for c, s in specs.items() if not s.outsiders and not s.nobodys}
    areas = {catalogue.owner(code) for code in specs}
    wrong: list[str] = []
    unknown: set[str] = set()
    slugs = [r.slug for r in pack.roles]
    if len(slugs) != len(set(slugs)):
        wrong.append("a role is named twice")
    for slug in slugs:
        if slug == SUPER_ROLE:
            wrong.append("Super administrator has every right; no pack names it")
        elif slug in specs:
            wrong.append(f"a role can't be named like a right: {slug!r}")
        elif not _SLUG.fullmatch(slug):
            wrong.append(f"{slug!r} is not a name for a role")
        elif (starts := catalogue.start_codes(slug)) and all(
            specs[c].outsiders for c in starts
        ):
            wrong.append(f"{slug!r} is an outsiders' role")

    def level(code: str) -> str:
        return level_of(specs[code]) or pack.levels.get(code, "")

    def fits(code: str, where: str) -> bool:
        if code not in specs:
            unknown.add(code)
        elif code not in givable:
            wrong.append(f"{where}: {code!r} is no right a pack may give")
        else:
            return True
        return False

    for code, proposed in pack.waiting.items():
        if code not in specs:
            unknown.add(code)
        elif specs[code].outsiders:
            wrong.append(f"waiting: {code!r} is an outsider's")
        if stray := sorted(set(proposed) - set(slugs)):
            wrong.append(f"waiting: {code!r} is proposed for unknown role {stray}")
    unknown |= {c for pair in pack.pairs for c in pair if c not in specs}
    unknown |= {
        c for c in (*pack.levels, *pack.nobody, *pack.by_level) if c not in specs
    }
    if bad := sorted(set(pack.levels.values()) - set(LEVELS)):
        wrong.append(f"unknown level {', '.join(bad)}")

    def of_areas(wanted: Mapping[str, tuple[str, ...]], where: str) -> set[str]:
        for area, levels in wanted.items():
            if area not in areas:
                unknown.add(area)
            if bad := sorted(set(levels) - set(LEVELS)):
                wrong.append(f"{where}: unknown level {', '.join(bad)}")
        return {
            code
            for code in givable
            if level(code) in wanted.get(catalogue.owner(code) or "", ())
        }

    found: dict[str, frozenset[str]] = {}
    for role in pack.roles:
        # a sensitive right is never picked up by a whole level: only by name;
        # and a level hands out only what was decided to go that way
        held = {
            c
            for c in of_areas(role.areas, role.slug)
            if c in pack.by_level and not specs[c].sensitive
        }
        for code in role.rights:
            # one that starts with no role is a pack's to give only by name,
            # in a role's own rights: never by a level or an area
            spec = specs.get(code)
            by_name = spec is not None and spec.nobodys and not spec.outsiders
            if by_name or fits(code, role.slug):
                held.add(code)
                if code in pack.waiting:
                    wrong.append(f"{role.slug}: {code!r} waits and is not given")
        unknown |= {c for c in role.without if c not in specs}
        held -= set(role.without) | set(pack.waiting)
        if back := sorted(with_opened(catalogue, held) & set(role.without)):
            wrong.append(
                f"{role.slug}: 'without' has no effect for {', '.join(back)}: "
                "another of its rights gives the same"
            )
        found[role.slug] = frozenset(held)
    placed = set(pack.waiting) | set(pack.nobody)
    placed |= of_areas(pack.nobody_areas, "nobody")
    for held_by in found.values():
        placed |= held_by
    unplaced = givable - with_opened(catalogue, placed)
    named = {*pack.waiting, *pack.nobody, *pack.by_level}
    named |= of_areas(pack.nobody_areas, "nobody")
    for role in pack.roles:
        named |= {*role.rights, *role.without}
    placed_as = Placed(
        found,
        tuple(sorted(unplaced)),
        tuple(sorted(unknown)),
        tuple(sorted(unplaced - named)),
        frozenset(named),
    )
    return placed_as, wrong


def findings(
    pack: RolePack, catalogue: PermissionCatalogue | None = None
) -> tuple[str, ...]:
    """What the load check says about a pack against the whole app: empty is
    good. A new right has to be put somewhere before the app loads cleanly.
    Every sort of finding is said at once: one hides no other."""
    catalogue = catalogue or active_permissions()
    placed, found = _place(pack, catalogue)
    found += [
        f"{code}: in no role, not waiting, not nobody's" for code in placed.unplaced
    ]
    found += [f"{word}: named by the pack, not in this app" for word in placed.unknown]
    for slug, held in placed.roles.items():
        found += [
            f"{slug}: gets the sensitive {code} only because another right opens it"
            for code in sorted(with_opened(catalogue, held) - held)
            if catalogue.require(code).sensitive
        ]
    quiet = {
        code
        for held in placed.roles.values()
        for code in with_opened(catalogue, held) - held
        if code not in placed.named and not catalogue.require(code).sensitive
    }
    found += [
        f"{code}: reaches a role only because another right opens it, named nowhere"
        for code in sorted(quiet)
    ]
    found += _left_unsaid(placed, catalogue)
    found += _start_gaps(placed, catalogue)
    found += _unpressable(placed, catalogue)
    return tuple(found)


def _left_unsaid(placed: Placed, catalogue: PermissionCatalogue) -> list[str]:
    """Rights that start with no role, that no role of the pack holds and the
    pack says nothing about: only a super administrator could use them. Taking
    lists out, loading them and an audience's own rights are so by design."""
    from dotmac_kernel.doctype_resource import all_resources, rights_by_design

    held: set[str] = set()
    for own in placed.roles.values():
        held |= with_opened(catalogue, own)
    said = held | placed.named | rights_by_design(all_resources())
    return [
        f"{code}: starts with no role, and the pack neither gives it, proposes it "
        "nor leaves it to nobody"
        for code in sorted(set(catalogue.codes()) - said)
        if (spec := catalogue.require(code)).nobodys and not spec.outsiders
    ]


def _start_gaps(placed: Placed, catalogue: PermissionCatalogue) -> list[str]:
    """Approval processes that start with a role the pack gives no right to
    approve them: nobody could, until somebody published another approver."""
    try:
        composed = active_contributions("approvals.processes")
    except ContributionError:
        return []  # nothing composed, or no approvals here
    gaps = set()
    for process in composed:
        said = getattr(process, "declaration", None)
        if said is None:
            continue
        for steps, _ in said.default_definition.routes:
            for step in steps:
                if step.kind != "approval":
                    continue
                for who in step.who:
                    if who.kind != "role" or said.act_permission not in (
                        catalogue.codes()
                    ):
                        continue
                    held = placed.roles.get(who.ref, frozenset())
                    if said.act_permission not in with_opened(catalogue, held):
                        gaps.add(
                            f"{said.code}: starts with the role {who.ref}, which "
                            f"the pack gives no {said.act_permission}"
                        )
    return sorted(gaps)


def unpressable(
    pack: RolePack, catalogue: PermissionCatalogue | None = None
) -> tuple[str, ...]:
    """Declared actions whose rights the pack gives, each to somebody, and no
    role all together (a person holds Staff and the role). A right the pack
    gives to nobody at all is a decision, not a gap."""
    catalogue = catalogue or active_permissions()
    return _unpressable(place(pack, catalogue), catalogue)


def _unpressable(placed: Placed, catalogue: PermissionCatalogue) -> tuple[str, ...]:
    from dotmac_kernel.doctype_resource import all_resources

    everybody = placed.roles.get(STAFF_ROLE, frozenset())
    people = [
        with_opened(catalogue, held | everybody) for held in placed.roles.values()
    ]
    anybody = frozenset().union(*people) if people else frozenset()
    gaps = set()
    for resource in all_resources():
        spec = resource.kind.declared.spec
        for action in spec.actions:
            said = action.permission
            needs = {said} if isinstance(said, str) else set(said)
            if needs <= anybody and not any(needs <= held for held in people):
                gaps.add(
                    f"Nobody can press {spec.code}.{action.code}: no role holds "
                    f"{' and '.join(sorted(needs))} together."
                )
    return tuple(sorted(gaps))


# ── Preview and applying ────────────────────────────────────────────────────


@dataclass(frozen=True)
class RoleChange:
    slug: str
    name: str
    new: bool
    #: everything the role will have that it has not now, opened rights too
    gains: tuple[str, ...]
    #: everything it will no longer have
    loses: tuple[str, ...]
    #: the rights written down and removed; the rest follows from them
    give: tuple[str, ...]
    take: tuple[str, ...]
    #: of the gains, those that are sensitive
    sensitive: tuple[str, ...]
    #: rights it has that the pack does not give: kept
    kept: tuple[str, ...]
    people: int
    #: pairs it will hold both halves of
    warnings: tuple[tuple[str, str], ...]
    #: rights it has now that the pack says it is without: a person decides
    unwanted: tuple[str, ...] = ()


@dataclass(frozen=True)
class Preview:
    roles: tuple[RoleChange, ...]
    #: (right, proposed role) still not given
    waiting: tuple[tuple[str, tuple[str, ...]], ...]
    unplaced: tuple[str, ...]
    seal: str
    #: words of the pack this app doesn't have
    unknown: tuple[str, ...] = ()
    #: rights of a module that is switched off: not given now
    off: tuple[str, ...] = ()
    #: rights the pack names nowhere: it is not applied while there are any
    unnamed: tuple[str, ...] = ()
    #: of those, the ones a person said to leave with nobody
    left: tuple[str, ...] = ()


def preview(
    db: Session,
    tenant_id: UUID,
    pack: RolePack,
    *,
    accept: Collection[str] = (),
    take: Mapping[str, Collection[str]] | None = None,
    leave: Collection[str] = (),
) -> Preview:
    """What applying would do. ``accept``: waiting rights now to be given to
    their proposed role. ``take``: rights to take from a role of the pack.
    ``leave``: rights the pack names nowhere, now said to stay with nobody."""
    catalogue = active_permissions()
    placed = place(pack, catalogue)
    take = take or {}
    if strange := sorted(set(accept) - set(pack.waiting)):
        raise RolePackError(f"not waiting: {', '.join(strange)}")
    left = set(leave)
    if strange := sorted(left - set(placed.unnamed)):
        raise RolePackError(f"the pack decides already: {', '.join(strange)}")
    unplaced = tuple(c for c in placed.unplaced if c not in left)
    unnamed = tuple(c for c in placed.unnamed if c not in left)
    if strange := sorted(set(take) - set(placed.roles)):
        raise RolePackError(f"not a role of the pack: {', '.join(strange)}")
    changes = []
    seen: dict[str, Any] = {}
    hidden = _rights_off()
    off: set[str] = set()
    for wanted in pack.roles:
        role = db.scalar(
            select(Role).where(Role.tenant_id == tenant_id, Role.slug == wanted.slug)
        )
        if role is not None and role.retired_at is not None:
            raise RolePackError(f"the role {wanted.slug!r} is retired")
        now: frozenset[str] = frozenset()
        people: list[str] = []
        if role is not None:
            now = frozenset(
                db.scalars(
                    select(RoleRight.code).where(
                        RoleRight.tenant_id == tenant_id,
                        RoleRight.role_id == role.id,
                    )
                )
            )
            people = sorted(
                str(party)
                for party in db.scalars(
                    select(PartyRoleGrant.party_id).where(
                        PartyRoleGrant.tenant_id == tenant_id,
                        PartyRoleGrant.role_id == role.id,
                    )
                )
            )
        adds = placed.roles[wanted.slug] | {
            code
            for code in accept
            if wanted.slug in pack.waiting[code] and catalogue.is_declared(code)
        }
        off |= adds & hidden
        adds -= hidden
        # a new row of a declared name starts with rights of its own: shown too
        start = catalogue.start_codes(wanted.slug) if role is None else frozenset()
        removed = frozenset(take.get(wanted.slug, ()))
        if absent := sorted(removed - now):
            raise RolePackError(f"{wanted.slug}: it has no {', '.join(absent)}")
        if clash := sorted(removed & adds):
            raise RolePackError(
                f"{wanted.slug}: {', '.join(clash)} both given and taken"
            )
        give = (adds | start) - now
        had = with_opened(catalogue, now)
        after = with_opened(catalogue, (now | give) - removed)
        if back := sorted(removed & after):
            raise RolePackError(
                f"{wanted.slug}: taking {', '.join(back)} has no effect: another "
                "of its rights gives the same"
            )
        gains = after - had
        changes.append(
            RoleChange(
                slug=wanted.slug,
                name=wanted.name if role is None else role.name,
                new=role is None,
                gains=tuple(sorted(gains)),
                loses=tuple(sorted(had - after)),
                give=tuple(sorted(give)),
                take=tuple(sorted(removed)),
                sensitive=tuple(
                    sorted(
                        c
                        for c in gains
                        if catalogue.is_declared(c) and catalogue.require(c).sensitive
                    )
                ),
                kept=tuple(sorted(now - adds - removed)),
                people=len(people),
                warnings=tuple(p for p in pack.pairs if set(p) <= after),
                unwanted=tuple(sorted(now & set(wanted.without))),
            )
        )
        seen[wanted.slug] = [sorted(now), people]
    waiting = tuple(
        sorted((c, s) for c, s in pack.waiting.items() if c not in set(accept))
    )
    seal = hashlib.sha256(
        json.dumps(
            [
                str(tenant_id),
                pack.code,
                pack.version,
                seen,
                [
                    [c.slug, c.new, c.gains, c.loses, c.give, c.take, c.warnings]
                    for c in changes
                ],
                waiting,
                unplaced,
                sorted(left),
            ]
        ).encode()
    ).hexdigest()
    return Preview(
        tuple(changes),
        waiting,
        unplaced,
        seal,
        placed.unknown,
        tuple(sorted(off)),
        unnamed,
        tuple(sorted(left)),
    )


def _rights_off() -> frozenset[str]:
    try:
        return loaded_modules().hidden_rights
    except ContributionError:
        return frozenset()  # nothing composed: nothing is off


def apply(
    db: Session,
    *,
    tenant_id: UUID,
    actor_party_id: UUID,
    pack: RolePack,
    seal: str,
    accept: Collection[str] = (),
    take: Mapping[str, Collection[str]] | None = None,
    leave: Collection[str] = (),
) -> Preview:
    """Do what ``preview`` showed, or nothing. Needs both rights of who
    administers: it changes the whole company at once."""
    role_rights.lock_access(db, tenant_id)
    mine = role_rights.held_codes(db, tenant_id, actor_party_id)
    if not {role_rights.MANAGE_ROLES, role_rights.GIVE_ROLES} <= mine:
        raise RoleRightsRefusal(
            "Only somebody who manages roles and gives them applies a pack."
        )
    shown = preview(db, tenant_id, pack, accept=accept, take=take, leave=leave)
    if shown.seal != seal:
        raise RoleRightsRefusal("Something changed since it was shown. Look again.")
    if shown.unnamed:
        more = len(shown.unnamed) - 5
        raise RoleRightsRefusal(
            "This pack has no decision by name for "
            + ", ".join(shown.unnamed[:5])
            + (f" and {more} more" if more > 0 else "")
            + ". It is not applied until it names them."
        )
    with db.begin_nested():  # all of it or none
        for change in shown.roles:
            role = db.scalar(
                select(Role).where(
                    Role.tenant_id == tenant_id, Role.slug == change.slug
                )
            )
            if role is None:
                role = Role(tenant_id=tenant_id, slug=change.slug, name=change.name)
                db.add(role)
                db.flush()
            for code in change.give:
                role_rights.give_right(
                    db,
                    tenant_id=tenant_id,
                    role_id=role.id,
                    code=code,
                    actor_party_id=actor_party_id,
                    reason=f"role pack {pack.code} {pack.version}",
                )
            for code in change.take:
                role_rights.take_right(
                    db,
                    tenant_id=tenant_id,
                    role_id=role.id,
                    code=code,
                    actor_party_id=actor_party_id,
                    reason=f"role pack {pack.code} {pack.version}",
                )
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="user",
            actor_id=str(actor_party_id),
            actor_party_id=actor_party_id,
            action="access.role_pack_applied",
            entity_type="role_pack",
            entity_id=pack.code,
            details={
                "version": pack.version,
                "seal": seal,
                "accepted": sorted(accept),
                # who and when are the record's own
                "left_with_nobody": list(shown.left),
                # before and after are in each right's own record
                "roles": {
                    c.slug: {"gained": list(c.gains), "lost": list(c.loses)}
                    for c in shown.roles
                },
            },
        )
    return shown


__all__ = [
    "PackRole",
    "Placed",
    "Preview",
    "RoleChange",
    "RolePack",
    "RolePackError",
    "apply",
    "place",
    "preview",
    "read_pack",
    "unpressable",
]
