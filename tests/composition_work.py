"""Level 2, "it works": what each composition really has, and its checks.

``inventory`` reads what each module declares; ``work_cases`` makes a case per
composition and surface from it, only where there is something to check, so no
case passes over nothing. One case runs in a process of its own:

    python tests/composition_work.py '{"listed": ..., "case": ...}'

It composes that set only, on a database migrated for every module
(``TEST_COMPOSITION_DATABASE_URL`` for its owner, ``DATABASE_URL`` for the app's
role), and fails on: a failed check, an import of a module outside the set while
checking, or a row written in a table of a module outside the set.

What it does not prove: a file's content, an event handler's effect where its
relationship has no scene, and what a task with arguments does.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pkgutil import resolve_name
from typing import Any

#: A module's own surfaces, checked while it is on.
SURFACES = (
    "records",
    "relationships",
    "lists",
    "doors",
    "exports",
    "imports",
    "files",
    "jobs",
    "events",
)
#: For a set with something switched off.
SWITCHED = ("nothing-active", "kept", "back")


def inventory(manifests: dict[str, Any], resources: Iterable[Any]) -> dict[str, Any]:
    """Module code to surface to the names it declares."""
    kinds: dict[str, list[str]] = {}
    for item in resources:
        kinds.setdefault(item.code.partition(".")[0], []).append(item.code)
    out = {}
    for code, m in manifests.items():
        own = sorted(kinds.get(code, ()))
        routers = [
            *m.api_routers,
            *m.web_routers,
            *(r for s in m.web_surfaces for r in s.routers),
        ]
        found = {
            "records": own,
            "lists": sorted(spec.code for spec in m.lists if spec.code not in own),
            "doors": sorted(
                {
                    f"{route.endpoint.__module__}:{route.endpoint.__qualname__}"
                    for router in routers
                    for route in getattr(router, "routes", ())
                    if "GET" in getattr(route, "methods", ()) and "{" not in route.path
                }
            ),
            "exports": sorted(d.code for d in m.datasets if d.export_permission),
            "imports": sorted(
                c.entry.code for c in m.contributions if c.point == "imports.kinds"
            ),
            "files": sorted(kind.code for kind in m.file_kinds),
            "jobs": sorted(
                job.code
                for job in m.jobs
                if str(getattr(job.plane, "value", job.plane)) == "tenant"
            ),
            "events": sorted(spec.name for spec in m.event_handlers),
            "permissions": sorted(p.code for p in m.permissions),
        }
        out[code] = {name: items for name, items in found.items() if items}
    return out


def _touched(listed: dict[str, Any], case: dict[str, Any], surface: str) -> list[str]:
    """The kinds, and their exports, that stay and were related to what is gone:
    the ones that could still want it."""
    gone, on = set(case["absent"]), set(case["modules"])
    sources = {
        r[3] for r in listed["relationships"] if r[1] in on and r[2] in gone
    }  # fmt: skip
    has = listed["surfaces"]
    return sorted(
        i for c in on for i in has.get(c, {}).get(surface, ()) if i in sources
    )


def _items(listed: dict[str, Any], case: dict[str, Any], surface: str) -> list[str]:
    has = listed["surfaces"]
    focus = set(case["focus"])
    on = set(case["modules"])
    if case["kind"] == "absent":
        return _touched(listed, case, surface)
    if surface == "relationships":
        if case["kind"] in ("pair", "triple", "configuration"):
            # between them; each one's own run in its ``alone`` set
            keep = [
                r
                for r in listed["relationships"]
                if r[1] != r[2] and {r[1], r[2]} <= focus
            ]
        else:
            keep = [r for r in listed["relationships"] if focus & {r[1], r[2]}]
        return [r[0] for r in keep if {r[1], r[2]} <= on]
    if surface in SWITCHED:
        gone = case["off"]
        kinds = ("doors", "lists", "exports", "jobs", "events", "permissions")
        if surface == "kept":
            kinds = ("records", "permissions")
        return [i for c in gone for k in kinds for i in has.get(c, {}).get(k, ())]
    if case["kind"] == "pair" and surface != "events":
        return []  # each module's own surfaces run in its ``alone`` set
    return [i for c in sorted(focus & on) for i in has.get(c, {}).get(surface, ())]


def work_cases(listed: dict[str, Any]) -> list[dict[str, Any]]:
    """Every (composition, surface) that has something, once per composition."""
    out, seen = [], set()
    for case in listed["cases"]:
        kind = case["kind"]
        # "all" is what tests/test_every_kind.py runs
        if case["reason"] or kind in ("all", "application"):
            continue
        key = json.dumps([case[k] for k in ("modules", "off", "absent", "focus")])
        key += kind if kind in ("absent", "off", "again") else ""
        if key in seen:
            continue
        seen.add(key)
        if kind == "off":
            # what stays is checked without the module in ``absent``
            surfaces: tuple[str, ...] = ("nothing-active", "kept")
        elif kind == "again":
            surfaces = ("back",)
        elif kind == "absent":
            surfaces = ("records", "exports")
        else:
            surfaces = SURFACES
        for surface in surfaces:
            if items := _items(listed, case, surface):
                out.append(
                    {
                        "id": f"{case['name']}:{surface}",
                        "surface": surface,
                        "items": items,
                        "case": case,
                    }
                )
    return out


# ── One case, in its own process ───────────────────────────────────────────


@contextmanager
def _world(manifests: list[Any]) -> Iterator[Any]:
    """Two organisations and a way in, as ``tests/test_every_kind.py`` makes it."""
    import sqlalchemy as sa
    from dotmac_kernel.testing.commands import Actor, tenant_session
    from dotmac_kernel.testing.kind_conformance import World, records_of

    organisations = (uuid.uuid4(), uuid.uuid4())
    owner = sa.create_engine(os.environ["TEST_COMPOSITION_DATABASE_URL"])
    with owner.begin() as connection:
        for organisation in organisations:
            connection.execute(
                sa.text(
                    "INSERT INTO tenants (id, name, slug, is_active) "
                    "VALUES (:id, :slug, :slug, true)"
                ),
                {"id": organisation, "slug": f"set-{organisation.hex[:12]}"},
            )
    owner.dispose()
    engine = sa.create_engine(os.environ["DATABASE_URL"])
    person = str(uuid.uuid4())

    @contextmanager
    def context(organisation: Any, rights: frozenset[str]) -> Iterator[Any]:
        actor = Actor(engine, organisation, person, frozenset(rights))
        with tenant_session(engine, organisation) as db:
            actor.sign_in(db)
            yield actor.context(db)

    records = records_of({m.code: m for m in manifests})
    yield World(context, *organisations, records)
    engine.dispose()


def rows(url: str, schemas: set[str] | None = None) -> dict[str, tuple[int, str]]:
    """Each table's row count and a fingerprint of its rows."""
    import sqlalchemy as sa

    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            tables = connection.execute(
                sa.text(
                    "SELECT schemaname, tablename FROM pg_tables WHERE "
                    "schemaname = 'public' OR schemaname LIKE 'mod\\_%'"
                )
            ).all()
            out = {}
            for schema, table in tables:
                if schemas is not None and schema not in schemas:
                    continue
                count, digest = connection.execute(
                    sa.text(
                        "SELECT count(*), coalesce(md5(string_agg(md5(t::text), '' "  # noqa: S608
                        "ORDER BY md5(t::text))), '') "
                        f'FROM "{schema}"."{table}" t'
                    )
                ).one()
                out[f"{schema}.{table}"] = (count, digest)
            return out
    finally:
        engine.dispose()


def _each(items: Iterable[Any], check: Callable[[Any], None], failed: list[str]) -> int:
    ran = 0
    for item in items:
        ran += 1
        try:
            check(item)
        except Exception as error:
            failed.append(f"{getattr(item, 'id', item)}: {error!r}"[:500])
    return ran


def _records(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    from dotmac_kernel.doctype_resource import all_resources
    from dotmac_kernel.testing.kind_conformance import assert_case, kind_cases

    jobs = {m.code: m.jobs for m in app.manifests}
    cases = []
    ran = 0
    for item in all_resources():
        if item.code not in items:
            continue
        try:
            cases += kind_cases(item, world.records, jobs)
        except Exception as error:  # a kind the kit can't make is a failure
            ran += 1
            failed.append(f"{item.code}: no cases: {error!r}"[:500])
    return ran + _each(cases, lambda case: assert_case(case, world), failed)


def _relationships(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    from dotmac_kernel.testing.kind_conformance import assert_case
    from dotmac_kernel.testing.relationship_conformance import relationship_cases

    cases = [case for name in items for case in relationship_cases(name)]
    return _each(cases, lambda case: assert_case(case, world), failed)


def _lists(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    from dotmac_kernel.testing.list_conformance import _query

    specs = {s.code: s for m in app.manifests for s in m.lists}

    def check(code: str) -> None:
        spec = specs[code]
        rights = frozenset({spec.read})
        with world.context(world.organisation, rights) as ctx:
            spec.reader.page(ctx, _query())
            spec.reader.ids(ctx, _query(q="nobody"), limit=10)

    return _each(items, check, failed)


def _doors(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    """A visitor who is not signed in gets no page and no data, and no fault."""
    from dotmac_kernel.effective_routes import iter_effective_routes
    from fastapi.testclient import TestClient

    client = TestClient(app.web, follow_redirects=False)
    public = set(app.public)
    routes = []
    for route in iter_effective_routes(app.web.routes):
        end = getattr(route, "endpoint", None)
        name = f"{end.__module__}:{end.__qualname__}" if end else ""
        if name in items and "{" not in route.path and route.path not in public:
            routes.append(route.path)

    def check(path: str) -> None:
        status = client.get(path).status_code
        assert status < 500, f"{path}: {status}"
        # a sign-in page itself answers 200
        assert status != 200 or "signin" in path or "login" in path, path

    return _each(sorted(set(routes)), check, failed)


def _exports(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    from dotmac_kernel.dataset_export import check_dataset_export
    from dotmac_kernel.list_export import ExportForbidden
    from dotmac_kernel.web_surfaces import STAFF

    datasets = {d.code: d for m in app.manifests for d in m.datasets}

    def check(code: str) -> None:
        data = datasets[code]
        rights = frozenset(filter(None, (data.permission, data.export_permission)))

        def ask(held: frozenset[str]) -> None:
            with world.context(world.organisation, held) as ctx:
                check_dataset_export(
                    ctx, data, file_type="csv", person_id=uuid.uuid4(), audience=STAFF
                )

        ask(rights)
        try:
            ask(rights - {data.export_permission})
        except ExportForbidden:  # any other fault is one
            return
        raise AssertionError("taken out without the right to")

    return _each(items, check, failed)


def _imports(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    from dotmac_imports.definitions import for_tenant

    kinds = {
        c.entry.code: c.entry
        for m in app.manifests
        for c in m.contributions
        if c.point == "imports.kinds"
    }

    def check(code: str) -> None:
        with world.context(world.organisation, frozenset()) as ctx:
            assert for_tenant(ctx.db, ctx.tenant_id, kinds[code]).code == code

    return _each(items, check, failed)


def _files(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    fed = {feed.kind for m in app.manifests for feed in m.file_feeds}

    def check(code: str) -> None:
        assert code in fed, "no module of this set feeds this file"

    return _each(items, check, failed)


def _jobs(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    from dotmac_kernel.testing.kind_conformance import _run_job

    jobs = {job.code: (m.code, job) for m in app.manifests for job in m.jobs}

    def check(code: str) -> None:
        module, job = jobs[code]
        with world.context(world.organisation, frozenset()) as ctx:
            _run_job(ctx, module, job)

    return _each(items, check, failed)


def _events(app: Any, items: list[str], world: Any, failed: list[str]) -> int:
    from dotmac_kernel.modules import ModuleRegistry

    held = {
        spec.name: spec for _, spec in ModuleRegistry(app.manifests).event_handlers()
    }

    def check(name: str) -> None:
        spec = held[name]
        if spec.handler:
            assert callable(resolve_name(spec.handler))

    return _each(items, check, failed)


_CHECKS = {
    "records": _records,
    "relationships": _relationships,
    "lists": _lists,
    "doors": _doors,
    "exports": _exports,
    "imports": _imports,
    "files": _files,
    "jobs": _jobs,
    "events": _events,
}


class _App:
    """A composed app and the manifests of the set."""

    def __init__(self, web: Any, manifests: list[Any], public: Iterable[str]) -> None:
        self.web, self.manifests, self.public = web, manifests, tuple(public)


def _whole(off: Iterable[str] = ()) -> tuple[Any, _App]:
    from dataclasses import replace

    from dotmac_kernel import create_app
    from dotmac_kernel.modules import ModuleManifest

    from app.example.assembly import assembly

    spec = replace(assembly, disabled_modules=assembly.disabled_modules | set(off))
    web = create_app(spec)
    manifests = [
        m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
        for m in assembly.modules
    ]
    return assembly, _App(web, manifests, assembly.public_route_paths)


def _active(app: _App, off: set[str]) -> dict[str, list[str]]:
    """What the composed app offers, by surface."""
    from dotmac_kernel.contributions import LoadedModules
    from dotmac_kernel.effective_routes import iter_effective_routes
    from dotmac_kernel.modules import ModuleRegistry

    registry = ModuleRegistry(app.manifests)
    loaded = LoadedModules.of(app.manifests, off)
    lists = app.web.state.list_registry
    return {
        "doors": sorted(
            f"{r.endpoint.__module__}:{r.endpoint.__qualname__}"
            for r in iter_effective_routes(app.web.routes)
            if getattr(r, "endpoint", None) is not None
        ),
        "lists": sorted(spec.code for spec in lists.lists()),
        "exports": sorted(
            d.code for m in app.manifests if m.code in loaded.codes for d in m.datasets
        ),
        "jobs": sorted(
            j.code for m in app.manifests if m.code in loaded.codes for j in m.jobs
        ),
        "events": sorted(s.name for _, s in registry.event_handlers(off)),
        "permissions": sorted(
            p.code
            for m in app.manifests
            for p in m.permissions
            if p.code not in loaded.hidden_rights
        ),
    }


def _switched(
    listed: dict[str, Any], case: dict[str, Any], surface: str, items: list[str]
) -> dict[str, Any]:
    off = set(case["off"])
    failed: list[str] = []
    if surface == "nothing-active":
        _, app = _whole(off)
        now = {i for found in _active(app, off).values() for i in found}
        ran = _each(items, lambda i: _expect(i not in now, "still active"), failed)
    elif surface == "back":
        _, before = _whole()
        was = _active(before, set())
        _whole(off)
        _, after = _whole()
        now = _active(after, set())
        ran = _each(was, lambda s: _expect(was[s] == now[s], "not as it was"), failed)
    else:  # kept: records and given rights are rows, and no row may change
        _, app = _whole()
        url = os.environ["TEST_COMPOSITION_DATABASE_URL"]
        with _world(app.manifests) as world:
            made = _seed(app, world, items, failed)
            before_rows = rows(url)
            _whole(off)
            _whole()
            after_rows = rows(url)
        ran = made + _each(
            before_rows,
            lambda t: _expect(before_rows[t] == after_rows.get(t), "rows changed"),
            failed,
        )
    return {"ran": ran, "failed": failed, "imports": [], "wrote_outside": []}


def _expect(good: bool, what: str) -> None:
    assert good, what


def _seed(app: _App, world: Any, items: list[str], failed: list[str]) -> int:
    """A record of each kind that will be off, and a role somebody holds."""
    from dotmac_kernel.doctype_resource import all_resources
    from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role
    from dotmac_kernel.testing.kind_conformance import _make

    with world.context(world.organisation, frozenset()) as ctx:
        role = Role(tenant_id=ctx.tenant_id, slug="kept", name="Kept")
        person = Party(
            tenant_id=ctx.tenant_id, party_type=PartyType.person, display_name="Kept"
        )
        ctx.db.add_all([role, person])
        ctx.db.flush()
        ctx.db.add(
            PartyRoleGrant(tenant_id=ctx.tenant_id, party_id=person.id, role_id=role.id)
        )
    kinds = [item for item in all_resources() if item.code in items]
    return _each(kinds, lambda item: _make(world, item), failed)


def run(listed: dict[str, Any], work: dict[str, Any]) -> dict[str, Any]:
    case, surface, items = work["case"], work["surface"], work["items"]
    if surface in SWITCHED:
        return _switched(listed, case, surface, items)

    from composition_parts import build, install_watch

    watch = install_watch(listed["packages"], case)
    web = build(listed, case, watch)
    seen = set(watch.seen)  # at start: level 1's business
    state = web.state
    app = _App(
        web,
        state.module_registry.startup_order(),
        state.assembly_spec.public_route_paths,
    )
    url = os.environ["TEST_COMPOSITION_DATABASE_URL"]
    outside = {
        f"mod_{short}"
        for code, short in listed["schemas"].items()
        if code not in case["modules"]
    }
    before = rows(url, outside)
    failed: list[str] = []
    with _world(list(app.manifests)) as world:
        ran = _CHECKS[surface](app, items, world, failed)
    after = rows(url, outside)
    return {
        "ran": ran,
        "failed": failed,
        "imports": [v for k, v in watch.seen.items() if k not in seen],
        "wrote_outside": sorted(t for t in before if before[t] != after.get(t)),
    }


if __name__ == "__main__":
    asked = json.loads(sys.stdin.read())
    print(json.dumps(run(asked["listed"], asked["case"])))
