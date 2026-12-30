"""Presses that no starting role can finish.

    python scripts/nobody_can.py [--unjudged] [--admin]

"Fine" means that SOME role (with Staff) can finish it: a person who holds one
particular role may still be unable to.

A person holds Staff and a role. A press needs the right to open the list it is
on, its own right, and the right to read what each compulsory box names (as the
box itself judges it). Read from the declarations of the composed example app
and the starting pack: no database, no request, no test. A role has what the
pack gives it and what a new role of its name starts with.

Two sorts of finding:

* no role holds the rights together, Administrator included: only a super
  administrator can;
* a role of daily work is given the press, but no such role holds all it needs:
  only Administrator can finish it.

A press no role of daily work is given at all (none holds a right of it beyond
what Staff has and beyond reading a list) is an administrator's own: it is
counted, not found (``--admin`` names each).

Looked at: the actions of every list (record pages and forms included), the
lines saved with a record, other modules' buttons and "new" links on a record,
the role an approval starts with, the staff web pages and the settings pages.
A hand-made page's press also needs the rights of the page it stands on: the
page at the same address, else the nearest one above it in its module.

An exemption comes only from a declaration: the pack's ``nobody``, a right of an
outsider, or a right no role is meant to start with (``rights_by_design``).
What can't be judged by reading is counted with its reason (``--unjudged``
names each).

Also (D-2072): each setting of a module that holds money, and each on a page
where another says, says which acts it checks; one whose act its saver holds is
marked ``guards``.

Exit 0 nothing found, 1 findings, 2 the check could not run.
"""

from __future__ import annotations

import logging
import os
import sys
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from itertools import combinations
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
#: The doctype machinery's own ``offered=``: which boxes it asks is known.
_DOCTYPE_FORMS: Final = frozenset({"_CreateForm", "_Action", "_ChangeForm"})
ADMIN: Final = "admin"
STAFF: Final = "staff"
ABOVE: Final = "opens the page it stands on"
NEVER_LOOKED_AT: Final = (
    "never looked at: rights a command asks while it runs; rows a role sees only "
    "of its own; an action that needs one of several boxes and marks none "
    "compulsory (approvals.items.approve); portals and other outsiders' presses; "
    "what a company setting switches off"
)


@dataclass(frozen=True)
class Need:
    right: str
    why: str


@dataclass(frozen=True)
class Press:
    module: str
    #: The list, record kind or process it is on.
    on: str
    code: str
    #: ``open``, ``action``, ``line``, ``button``, ``approval``, ``page``.
    sort: str
    needs: tuple[Need, ...]
    #: The rights of the press itself: only these can exempt it.
    own: frozenset[str] = frozenset()
    #: Judged for this one role (the one an approval starts with).
    role: str = ""


@dataclass
class Roles:
    """What each role holds, Staff's rights included."""

    held: Mapping[str, frozenset[str]]
    #: the rights that open a list: seeing is not being given a press
    reads: frozenset[str] = frozenset()
    outsiders: frozenset[str] = frozenset()
    #: right -> the declaration that says no role is meant to start with it
    meant: Mapping[str, str] = field(default_factory=dict)
    #: right -> roles the pack proposes; nobody holds it until it is ticked
    waiting: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Finding:
    press: Press
    #: right -> the roles that hold it
    holders: Mapping[str, tuple[str, ...]]
    #: two roles that together would hold everything, if any
    pair: tuple[str, str] | None
    #: Administrator can; no role of daily work can
    admin_can: bool = False


@dataclass
class Result:
    judged: int = 0
    findings: list[Finding] = field(default_factory=list)
    #: (reason, place)
    unjudged: list[tuple[str, str]] = field(default_factory=list)
    #: (declaration, place)
    exempt: list[tuple[str, str]] = field(default_factory=list)
    admin_only: list[Press] = field(default_factory=list)

    def cannot(self, why: str, place: str) -> None:
        if (why, place) not in self.unjudged:
            self.unjudged.append((why, place))


@dataclass
class World:
    """The declarations read."""

    lists: Any
    records: Any
    #: code -> the data object a box picks from
    datasets: Mapping[str, Any]
    resources: tuple[Any, ...] = ()
    processes: tuple[Any, ...] = ()
    #: (module, path, method, rights) of each staff web route
    routes: tuple[tuple[str, str, str, tuple[str, ...]], ...] = ()
    #: (module, page)
    settings: tuple[tuple[str, Any], ...] = ()
    #: modules whose manifest says they hold money
    money: frozenset[str] = frozenset()


# -- what a press needs -------------------------------------------------------


def _rights(said: Any) -> tuple[str, ...]:
    return (said,) if isinstance(said, str) else tuple(said)


def _unasked(obj: Any, name: str) -> str:
    """Why a compulsory box of a doctype form need not be picked, else ``""``."""
    sort = type(obj).__name__
    if sort == "_CreateForm":
        return ""
    asks = {item.name for item in obj.said.ask}
    if sort == "_ChangeForm" and name not in asks:
        return "a change form keeps what the record already holds"
    if obj.said.now is not None:
        return "a question that may open with what the record already holds"
    return ""


def box_needs(
    world: World, action: Any, place: str, result: Result, skip: str = ""
) -> list[Need]:
    """The rights to pick what each compulsory box of ``action`` asks."""
    from dotmac_kernel.list_of import _record_rights
    from dotmac_kernel.record_kind import _Links

    for box in action.fields:
        if not box.required and (
            box.kind == "record" or isinstance(box.options, _Links)
        ):
            result.cannot("an optional record box", f"{place} box {box.name}")
    offered = getattr(action, "offered", None)
    obj = getattr(offered, "__self__", None)
    if offered is not None and type(obj).__name__ not in _DOCTYPE_FORMS:
        if any(f.required for f in action.fields):
            result.cannot("the action chooses its own boxes", place)
        return []
    needs: list[Need] = []
    for box in action.fields:
        if not box.required or box.name == skip:
            continue
        where = f"{place} box {box.name}"
        linked = isinstance(box.options, _Links)
        if box.kind != "record" and not linked:
            made = box.options
            if box.kind == "select" and callable(made):
                source = getattr(made, "__qualname__", type(made).__name__)
                if type(made).__name__ != "_Offered":
                    result.cannot(
                        "choices made by the module's own code",
                        f"{where} ({source})",
                    )
            continue
        if obj is not None and (why := _unasked(obj, box.name)):
            result.cannot(why, where)
            continue
        if linked:
            code = box.options.code
            data = world.datasets.get(code)
            if data is None:
                result.cannot("a box of data that is not installed", f"{where} {code}")
                continue
            if code == "party.party":
                result.cannot(
                    "which persons a person box shows (judged: the right of the "
                    "list only)",
                    where,
                )
            needs += [
                Need(right, f"box {box.name} picks {code}")
                for right in _record_rights(data)
            ]
        elif box.record in world.records.kinds():
            read = world.records.list_of(box.record).read
            needs.append(Need(read, f"box {box.name} picks a {box.record}"))
        else:
            result.cannot("a record box naming no record kind", where)
    return needs


def _action_of(spec: Any, code: str) -> Any:
    return next((a for a in spec.actions if a.code == code), None)


def _on_list(world: World, spec: Any, action: Any, result: Result) -> list[Need]:
    """Everything a press of ``action`` on its own list needs."""
    place = f"{spec.code}.{action.code}"
    return [
        Need(spec.read, f"opens {spec.code}"),
        *(Need(right, "the press") for right in _rights(action.permission)),
        *box_needs(world, action, place, result),
    ]


def _actions(world: World, result: Result) -> list[Press]:
    out = []
    for spec in world.lists.lists():
        module = world.lists.owner(spec.code)
        out.append(
            Press(
                module,
                spec.code,
                "(open)",
                "open",
                (Need(spec.read, f"opens {spec.code}"),),
                frozenset({spec.read}),
            )
        )
        for action in spec.actions:
            out.append(
                Press(
                    module,
                    spec.code,
                    action.code,
                    "action",
                    tuple(_on_list(world, spec, action, result)),
                    frozenset(_rights(action.permission)),
                )
            )
    return out


def _lines(world: World, result: Result) -> list[tuple[Press, Press | None]]:
    """A new line saved with its record goes through the line's own "new"; each
    with the press on the record itself."""
    out: list[tuple[Press, Press | None]] = []
    for item in world.resources:
        head = item.kind.declared.spec
        try:
            module = world.lists.owner(head.code)
        except KeyError:  # not composed as a list: nothing of it is offered
            if getattr(item, "lines", ()):
                result.cannot("lines of a record with no list", head.code)
            continue
        adds = getattr(item, "line_adds", {})
        for line in getattr(item, "lines", ()):
            spec = line.kind.declared.spec
            create = _action_of(spec, "create")
            if create is None:
                continue
            parent = line.model.__kind__.parent
            place = f"{spec.code}.create"
            extra = [
                *(Need(r, "a new line") for r in _rights(create.permission)),
                *box_needs(world, create, place, result, skip=parent),
            ]
            for action in head.actions:
                added = action.code in adds and adds[action.code][0] is line
                if action.code not in ("create", "change") and not added:
                    continue
                needs = tuple(_on_list(world, head, action, result))
                own = frozenset(_rights(action.permission))
                there = Press(module, head.code, action.code, "action", needs, own)
                press = Press(
                    module,
                    head.code,
                    f"{action.code} with a line of {spec.code}",
                    "line",
                    (*needs, *extra),
                    there.own,
                )
                out.append((press, there))
    return out


def _shortcuts(world: World, result: Result) -> list[tuple[Press, Press | None]]:
    """Buttons and "new" links on a record, each with the press it leads to."""
    records, lists = world.records, world.lists
    found: list[tuple[Press, Press | None]] = []
    seen: set[tuple[str, str]] = set()

    def target(list_code: str, action_code: str, place: str) -> tuple[Any, Any]:
        try:
            spec = lists.get(list_code)
        except KeyError:
            result.cannot("a link to a list that is not installed", place)
            return None, None
        action = _action_of(spec, action_code)
        if action is None:
            result.cannot("a link to an action that is not installed", place)
        return spec, action

    def add(module: str, of: str, code: str, list_code: str, action_code: str) -> None:
        place = f"{of}: {code}"
        spec, action = target(list_code, action_code, place)
        if action is None:
            return
        needs = _on_list(world, spec, action, result)
        there = Press(module, spec.code, action.code, "action", tuple(needs))
        source = Need(records.list_of(of).read, f"reads the {of} it stands on")
        press = Press(
            module,
            of,
            f"{code} -> {spec.code}.{action.code}",
            "button",
            (source, *needs),
            frozenset(_rights(action.permission)),
        )
        found.append((press, there))

    kinds = records.kinds()
    for kind in kinds:
        for module, button in records.buttons_for(kind):
            if (module, button.key) in seen:
                continue
            seen.add((module, button.key))
            if button.route:
                needs = [Need(button.permission, "the button")]
                if button.of in kinds:
                    read = records.list_of(button.of).read
                    needs.insert(0, Need(read, f"reads the {button.of} it stands on"))
                found.append(
                    (
                        Press(
                            module,
                            button.of,
                            button.key,
                            "button",
                            tuple(needs),
                            frozenset({button.permission}),
                        ),
                        None,
                    )
                )
            else:
                add(module, button.of, button.key, button.list_code, button.action)
    for relation in records.relations():
        if relation.create and relation.of in kinds:
            module = records.relation_owner(relation.of, relation.key)
            add(
                module,
                relation.of,
                relation.key,
                relation.list_code,
                relation.create,
            )
    return found


def _approvals(world: World, result: Result) -> list[Press]:
    out = []
    kinds = world.records.kinds()
    for process in world.processes:
        said = getattr(process, "declaration", None)
        if said is None:
            result.cannot("an approval process without a declaration", str(process))
            continue
        kind = said.kind or said.record
        needs = [Need(said.act_permission, "decides it")]
        if kind in kinds:
            read = world.records.list_of(kind).read
            needs.append(Need(read, f"opens the {kind} to be decided"))
        else:
            result.cannot("an approval whose item is no record kind", said.code)
        for steps, _ in said.default_definition.routes:
            for step in steps:
                if step.kind != "approval":
                    continue
                for who in step.who:
                    if who.kind != "role":
                        result.cannot(
                            "an approver who is not named by a role", said.code
                        )
                        continue
                    press = Press(
                        said.code.partition(".")[0],
                        said.code,
                        f"approve, starts with the role {who.ref}",
                        "approval",
                        tuple(needs),
                        frozenset({said.act_permission}),
                        role=who.ref,
                    )
                    if press not in out:
                        out.append(press)
    return out


def _address(path: str) -> tuple[str, ...]:
    """A path's parts, a parameter the same whatever it is called."""
    return tuple(
        "{}" if part.startswith("{") else part for part in path.split("/") if part
    )


def _page_of(
    pages: Mapping[tuple[str, tuple[str, ...]], tuple[str, ...]],
    module: str,
    path: str,
) -> tuple[str, ...] | None:
    """The rights of the page a press stands on; ``None``: there is none."""
    address = _address(path)
    while len(address) > 1:  # the surface's own root is above everything
        if (found := pages.get((module, address))) is not None:
            return found
        address = address[:-1]
    return None


def _pages(world: World, result: Result) -> list[Press]:
    out = []
    pages: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {}
    for module, path, method, rights in world.routes:
        if method == "GET":
            key = (module, _address(path))
            pages[key] = tuple(dict.fromkeys((*pages.get(key, ()), *rights)))
    for module, path, method, rights in world.routes:
        place = f"{method} {path}"
        if not rights:
            result.cannot("a page guarded by no declared right", f"{module} {place}")
            continue
        if method != "GET":
            result.cannot("the boxes of a hand-made page form", f"{module} {place}")
        needs = tuple(Need(right, "the page") for right in rights)
        if method != "GET":
            above = _page_of(pages, module, path)
            if above is None:
                result.cannot(
                    "cannot tell: a press with no page above it", f"{module} {place}"
                )
                continue
            needs += tuple(Need(right, ABOVE) for right in above)
        out.append(Press(module, path, method, "page", needs, frozenset(rights)))
    for module, page in world.settings:
        if not page.read:
            continue
        read = (Need(page.read, "opens the settings page"),)
        on = f"settings {page.code}"
        out.append(Press(module, on, "(open)", "page", read, frozenset({page.read})))
        out += _saves(module, page, read)
    return out


def _saves(module: str, page: Any, read: tuple[Need, ...]) -> list[Press]:
    """One press for each different right that changes a field of the page; a
    field seen by who may change it needs no right to the page beside it."""
    from dotmac_settings_admin.access import rights_of

    ways: dict[tuple[str, bool], None] = {}
    for f in page.fields:
        if f.shown == "system" or f.area == "personal":
            continue
        see, change = rights_of(page, f)
        ways[(change, change in see[1:])] = None
    if not page.fields and page.manage:  # a page the module draws itself
        ways[(page.manage, False)] = None
    on = f"settings {page.code}"
    out = []
    for right, opens in ways:
        needs = (Need(right, "saves"),) if opens else (*read, Need(right, "saves"))
        code = "save" if len(ways) == 1 else f"save ({right})"
        out.append(Press(module, on, code, "page", needs, frozenset({right})))
    return out


# -- settings that check their own saver ---------------------------------------


def checked(world: World, roles: Roles, codes: frozenset[str]) -> list[str]:
    """What keeps the guarded settings whole: a field of a module that holds money,
    or of a page on which another field says, says which acts it checks; no role
    that may change it without the settings area's right holds all the rights of
    one of them. There is no exception list.
    """
    from dotmac_settings_admin.access import MANAGE, rights_of

    out = []
    for module, page in world.settings:
        judged = module in world.money or any(
            other.checks is not None for other in page.fields
        )
        for f in page.fields:
            if f.area == "personal" or f.shown == "system":
                continue
            where = f"{page.code} {f.area}/{f.key}"
            if f.checks is None:
                if f.guards:
                    out.append(f"{where}: guards, and names no act it checks")
                elif judged:
                    out.append(f"{where}: does not say what it checks")
                continue
            if f.guards and not f.checks:
                out.append(f"{where}: guards, and names no act it checks")
            for code in sorted({c for act in f.checks for c in act} - codes):
                out.append(f"{where}: checks a right that does not exist: {code}")
            if f.guards:
                continue
            see, change = rights_of(page, f)
            for slug, held in sorted(roles.held.items()):
                if MANAGE in held or change not in held or held.isdisjoint(see):
                    continue
                for act in f.checks:
                    if set(act) <= held:
                        out.append(
                            f"{where}: not guarded, and {slug} may change it and "
                            f"holds {' + '.join(act)}"
                        )
    return out


# -- judging ------------------------------------------------------------------


def _finder(roles: Roles) -> Callable[[frozenset[str]], list[str]]:
    def able(needed: frozenset[str]) -> list[str]:
        return sorted(slug for slug, held in roles.held.items() if needed <= held)

    return able


def _given_to_daily_work(own: frozenset[str], roles: Roles) -> bool:
    """Some role of daily work holds a right of the press, beyond what everybody
    hired has and beyond reading a list: the product offers it to them."""
    beyond = own - roles.held.get(STAFF, frozenset()) - roles.reads
    return any(beyond & held for slug, held in roles.held.items() if slug != ADMIN)


def judge_one(press: Press, roles: Roles, result: Result) -> bool:
    """Whether somebody can finish it; a finding or an exemption is kept."""
    needed = frozenset(need.right for need in press.needs)
    place = f"{press.on} {press.code}"
    if needed & roles.outsiders:
        result.cannot("a press of somebody outside the company", place)
        return True
    result.judged += 1
    if press.role:
        if press.role not in roles.held:
            result.cannot("an approval role the pack doesn't have", place)
            return True
        if needed <= roles.held[press.role]:
            return True
    else:
        able = _finder(roles)(needed)
        if able and able != [ADMIN]:
            return True
    admin_can = not press.role and needed <= roles.held.get(ADMIN, frozenset())
    if admin_can and not (press.own and _given_to_daily_work(press.own, roles)):
        result.admin_only.append(press)
        return True
    anybody = frozenset().union(*roles.held.values())
    # the press's own rights, and that of the page it is on: a page declared
    # nobody's is meant so, whatever is pressed on it
    page = {n.right for n in press.needs if n.why in (f"opens {press.on}", ABOVE)}
    for right in sorted((press.own | page) - anybody):
        if said := roles.meant.get(right):
            result.exempt.append((said, f"{place} ({right})"))
            return True
    holders = {
        right: tuple(sorted(s for s, held in roles.held.items() if right in held))
        for right in sorted(needed)
    }
    pair = next(
        (
            (a, b)
            for a, b in combinations(sorted(set(roles.held) - {ADMIN}), 2)
            if not press.role and needed <= roles.held[a] | roles.held[b]
        ),
        None,
    )
    result.findings.append(Finding(press, holders, pair, admin_can))
    return False


def judge(world: World, roles: Roles) -> Result:
    result = Result()
    roles = replace(roles, reads=frozenset(s.read for s in world.lists.lists()))
    for press in (*_actions(world, result), *_approvals(world, result)):
        judge_one(press, roles, result)
    able = _finder(roles)

    def can(press: Press) -> bool:
        found = able(frozenset(n.right for n in press.needs))
        return any(slug != ADMIN for slug in found)

    # where the press it builds on can't be finished, that one says it already
    for press, there in (*_lines(world, result), *_shortcuts(world, result)):
        if there is None or can(there):
            judge_one(press, roles, result)
        else:
            what = "a new line" if press.sort == "line" else "a button or link"
            result.cannot(
                f"{what} on a press no role of daily work can finish",
                f"{press.on} {press.code}",
            )
    for press in _pages(world, result):
        judge_one(press, roles, result)
    return result


# -- saying -------------------------------------------------------------------


def _why(finding: Finding, roles: Roles) -> list[str]:
    said: dict[str, list[str]] = {}
    for need in finding.press.needs:
        words = said.setdefault(need.right, [])
        if need.why not in words:
            words.append(need.why)
    out = []
    for right, words in sorted(said.items()):
        held = finding.holders[right]
        shown = "every role" if len(held) == len(roles.held) else ", ".join(held)
        if not held:
            shown = "NO ROLE"
            if proposed := roles.waiting.get(right):
                shown += f" (waiting, proposed for {', '.join(proposed)})"
        out.append(f"    {right} ({'; '.join(words)}): {shown}")
    return out


def render(result: Result, roles: Roles) -> str:
    """Findings by module; presses of one list that lack the same are one."""
    groups: dict[tuple[str, str, tuple[str, ...], str, bool], list[Finding]] = {}
    for found in result.findings:
        needed = tuple(sorted({n.right for n in found.press.needs}))
        press = found.press
        key = (press.module, press.on, needed, press.role, found.admin_can)
        groups.setdefault(key, []).append(found)
    out: list[str] = []
    module = ""
    for key in sorted(groups):
        held = groups[key]
        if key[0] != module:
            module = key[0]
            out.append(f"== {module}")
        presses = ", ".join(f.press.code for f in held)
        who = "only Administrator" if key[4] else "only a super administrator"
        if key[3]:
            who = f"the role {key[3]} can't"
        out.append(f"  {key[1]}: {presses} [{who}]")
        out += _why(held[0], roles)
        if held[0].pair:
            out.append(f"    two roles together would: {' + '.join(held[0].pair)}")
    out.append("")
    out.append(
        f"nobody can: {result.judged} judged; {len(result.findings)} findings in "
        f"{len(groups)} groups ({sum(not f.admin_can for f in result.findings)} "
        "only a super administrator can); "
        f"{len(result.admin_only)} an administrator's own"
    )
    for title, held in (
        ("meant so by a declaration", result.exempt),
        ("not judged", result.unjudged),
    ):
        counted: dict[str, int] = {}
        for why, _ in held:
            counted[why] = counted.get(why, 0) + 1
        out.append(f"{title}: {len(held)}")
        out += [f"  {n} {why}" for why, n in sorted(counted.items())]
    out.append(NEVER_LOOKED_AT)
    return "\n".join(out)


# -- reading the application --------------------------------------------------


def _route_rights(route: Any) -> tuple[str, ...]:
    from dotmac_kernel.permissions import PERMISSION_CODE_ATTR

    dependant = getattr(route, "dependant", None)
    stack = [] if dependant is None else list(dependant.dependencies)
    found: set[str] = set()
    while stack:
        dep = stack.pop()
        if isinstance(code := getattr(dep.call, PERMISSION_CODE_ATTR, None), str):
            found.add(code)
        stack.extend(dep.dependencies)
    return tuple(sorted(found))


def _routes(manifests: Any) -> tuple[tuple[str, str, str, tuple[str, ...]], ...]:
    from dotmac_kernel.web_surfaces import STAFF

    out = []
    for manifest in manifests:
        for surface in getattr(manifest, "web_surfaces", ()):
            if surface.audience != STAFF:
                continue
            for router in surface.routers:
                for route in router.routes:
                    for method in sorted(getattr(route, "methods", None) or ()):
                        if method != "HEAD":
                            path = f"{surface.code}{route.path}"  # type: ignore[attr-defined]
                            rights = _route_rights(route)
                            out.append((manifest.name, path, method, rights))
    return tuple(out)


def _compose() -> Any:
    """The example app of this tree. Nothing is opened: the addresses only have
    to be readable."""
    for name in ("DATABASE_URL", "PLATFORM_DATABASE_URL"):
        os.environ.setdefault(name, "postgresql+psycopg://x:x@127.0.0.1:1/x")
    os.environ.setdefault("TRUSTED_PROXY_NETWORKS", "192.0.2.1/32")
    sources = [str(p) for p in sorted(ROOT.glob("packages/*/src"))]
    sys.path[:0] = [str(ROOT), *sources]
    logging.disable(logging.CRITICAL)
    from scripts.relationship_register import _stand_in_compiled_parts

    _stand_in_compiled_parts()
    import dotmac_kernel
    from dotmac_kernel.module_choice import assume_released_when_unread

    if not Path(dotmac_kernel.__file__).resolve().is_relative_to(ROOT):
        raise RuntimeError("the kernel imported is not this tree's")
    assume_released_when_unread()
    from app.example.main import app

    return app


def read() -> tuple[World, Roles]:
    app = _compose()
    from dotmac_kernel import role_pack
    from dotmac_kernel.contributions import active_contributions, installed_datasets
    from dotmac_kernel.doctype_resource import all_resources, rights_by_design
    from dotmac_kernel.permissions import STAFF_ROLE, active_permissions
    from dotmac_staff_workspace.packs import standard_pack

    state = app.state
    catalogue = active_permissions()
    pack = standard_pack()
    # a right both given and waiting can't be applied; read as if it waits
    both = {c for r in pack.roles for c in r.rights if c in pack.waiting}
    roles = tuple(
        replace(r, rights=tuple(c for c in r.rights if c not in both))
        for r in pack.roles
    )
    placed = role_pack.place(replace(pack, roles=roles))

    def held(slug: str) -> set[str]:
        given = placed.roles.get(slug, frozenset()) | catalogue.start_codes(slug)
        return role_pack.with_opened(catalogue, given)

    staff = held(STAFF_ROLE)
    nobody = set(pack.nobody) | {
        code
        for code in catalogue.codes()
        if role_pack.level_of(catalogue.require(code))
        in pack.nobody_areas.get(catalogue.owner(code) or "", ())
    }
    meant = dict.fromkeys(
        rights_by_design(all_resources()), "a right no role is meant to start with"
    )
    meant |= dict.fromkeys(nobody, "the pack says nobody's")
    world = World(
        money=frozenset(
            manifest.code
            for manifest in state.assembly_spec.modules
            if getattr(manifest, "keeps_money", False)
            or getattr(manifest, "money_tables", ())
        ),
        lists=state.list_registry,
        records=state.record_registry,
        datasets={data.code: data for data in installed_datasets()},
        resources=all_resources(),
        processes=tuple(active_contributions("approvals.processes")),
        routes=_routes(state.assembly_spec.modules),
        settings=tuple(
            (state.settings_page_registry.owner(page.code), page)
            for page in state.settings_page_registry.pages()
        ),
    )
    return world, Roles(
        held={slug: frozenset(held(slug) | staff) for slug in placed.roles},
        outsiders=frozenset(
            c for c in catalogue.codes() if catalogue.require(c).outsiders
        ),
        meant=meant,
        waiting=pack.waiting,
    )


def main(argv: list[str]) -> int:
    try:
        world, roles = read()
        result = judge(world, roles)
        from dotmac_kernel.permissions import active_permissions

        unmarked = checked(world, roles, frozenset(active_permissions().codes()))
    except Exception:  # a check that could not run is not a clean one
        traceback.print_exc()
        return 2
    print(render(result, roles))
    print(f"settings that check their saver: {len(unmarked)} findings")
    for line in unmarked:
        print(f"  {line}")
    if "--unjudged" in argv:
        for why, place in sorted(result.unjudged):
            print(f"not judged: {why}: {place}")
        for why, place in sorted(result.exempt):
            print(f"meant so: {why}: {place}")
    if "--admin" in argv:
        for press in result.admin_only:
            print(f"administrator's own: {press.module} {press.on} {press.code}")
    return 1 if result.findings or unmarked else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
