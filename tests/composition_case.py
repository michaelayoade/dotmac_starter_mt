"""One composition in a process of its own: record kinds are kept per process.

    python tests/composition_case.py list
    python tests/composition_case.py load  '{"listed": ..., "case": ...}'
    python tests/composition_case.py together <file> [<side by side>]
    python tests/composition_case.py configurations

``configurations`` puts the small financial applications together and prints
what each still misses. ``load`` and ``list`` print one line of JSON.
``together`` puts every written set together, one process each, and writes which
did: the register counts "able to start" from that file of this commit and
nothing else. Needs the addresses the kernel reads on import (``together`` says
its own); no database is opened.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import subprocess
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def listed() -> dict[str, Any]:
    """The cases, and what the whole app declares that they are made from."""
    from composition_parts import declared

    found = declared()
    from composition_declared import (
        APPLICATIONS,
        CONFIGURATIONS,
        TRIPLES,
        VARIANTS,
    )
    from composition_work import inventory
    from dotmac_kernel.doctype_resource import all_resources
    from dotmac_kernel.modules import ModuleManifest
    from dotmac_kernel.relationships import relationships
    from dotmac_kernel.testing.compositions import compositions

    assembly = importlib.import_module("app.example.assembly").assembly
    manifests = {}
    for held in assembly.modules:
        manifest = (
            held
            if isinstance(held, ModuleManifest)
            else ModuleManifest.from_feature(held)
        )
        manifests[manifest.code] = manifest
    register = relationships(list(manifests.values()))
    # what each set is made from: a module whose records take numbers can't
    # start without Numbering (the start refuses), so it is pulled in
    made_of = {code: _numbered(m) for code, m in manifests.items()}
    # the reference application's own modules: no platform package behind them
    host = sorted(
        code
        for code, (module, _) in found["recipes"].items()
        if module == "app.assembly" and not found["packages"][code]
    )
    cases = compositions(
        made_of,
        register,
        TRIPLES,
        APPLICATIONS,
        host,
        found["connections"],
        CONFIGURATIONS,
    )
    # a set that composes a variant takes what that variant needs, not what the
    # whole application's one needs
    taken = {}
    for name, variants in VARIANTS.items():
        held = {
            **made_of,
            **{code: _numbered(_variant(ref)) for code, ref in variants.items()},
        }
        sets = compositions(
            held,
            (),
            host=host,
            connections=found["connections"],
            configurations={name: CONFIGURATIONS[name]},
        )
        for case in sets:
            if case.name == f"configuration:{name}":
                taken[case.name] = case
    cases = tuple(taken.get(case.name, case) for case in cases)
    return {
        **found,
        "host_modules": host,
        "surfaces": inventory(manifests, all_resources()),
        "relationships": [
            [r.id, r.module, r.target_module, r.source] for r in register
        ],
        "schemas": {
            code: m.short_code for code, m in manifests.items() if m.short_code
        },
        "cases": [asdict(case) for case in cases],
        "variants": {f"configuration:{n}": v for n, v in VARIANTS.items()},
        "needs": {
            code: sorted({*m.dependencies, *m.tenant_dependencies})
            for code, m in manifests.items()
        },
        "works_with": {code: sorted(m.works_with) for code, m in manifests.items()},
        "permissions": {
            code: sorted(p.code for p in m.permissions) for code, m in manifests.items()
        },
        # a column or event that names another module without saying it
        "undeclared": sorted(
            [r.module, r.target_module, r.id, r.source]
            for r in register
            if r.need == "undeclared"
        ),
    }


def _variant(ref: str) -> Any:
    module, _, name = ref.partition(":")
    return getattr(importlib.import_module(module), name)


def _numbered(manifest: Any) -> Any:
    """``manifest`` needing Numbering where the start would ask for it."""
    from dotmac_kernel.record_numbers import takes_numbers

    if not takes_numbers(manifest) or "numbering" in manifest.dependencies:
        return manifest
    return replace(manifest, dependencies=(*manifest.dependencies, "numbering"))


def set_key(case: dict[str, Any]) -> str:
    """Two cases with the same key are one set, run once."""
    key = [case[k] for k in ("modules", "off", "absent", "reason")]
    # a small application may compose another variant of the same modules
    if case["kind"] in ("absent", "off", "again", "application", "all") or case[
        "name"
    ].startswith("configuration:FC"):
        key.append(case["name"])
    return json.dumps(key)


def _ledger() -> None:
    """What the kernel holds beside the app: every key has its table."""
    import sqlalchemy as sa
    from dotmac_kernel.models import Base

    sa.orm.configure_mappers()
    for table in Base.metadata.tables.values():
        for key in table.foreign_keys:
            key.column  # noqa: B018 - raises where the other table isn't there


def _offered(app: Any) -> tuple[set[tuple[str, str]], set[str]]:
    """Web pages as (module, route name), and the codes of the lists a page
    serves (the registry also holds those of switched-off modules)."""
    from dotmac_kernel.effective_routes import iter_effective_routes
    from dotmac_kernel.lists import LIST_SLOT_ATTR

    pages, lists = set(), set()
    for route in iter_effective_routes(app.routes):
        parts = str(route.name).split(":")
        if len(parts) == 5 and parts[0] == "web":
            pages.add((parts[2], str(route.name)))
        endpoint = getattr(route.original, "endpoint", None)
        if code := getattr(endpoint, LIST_SLOT_ATTR, None):
            lists.add(str(code))
    return pages, lists


def _off(case: dict[str, Any]) -> dict[str, list[str]]:
    """The whole app without these, as the Modules page does it: what of theirs
    is still offered, and what of the others' is lost. ``again``: and whole
    again, where nothing may be missing."""
    from dotmac_kernel import create_app
    from dotmac_kernel.modules import ModuleManifest, ModuleRegistry

    assembly = importlib.import_module("app.example.assembly").assembly
    listed = [
        m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
        for m in assembly.modules
    ]
    gone = set(case["off"])
    # a link runs exactly while all it joins run: its pages go with any of them
    links = {m.code for m in ModuleRegistry._with_links(listed) if gone & set(m.joins)}
    away = gone | links
    full = create_app(assembly)
    pages, lists = _offered(full)
    owners = {code: full.state.list_registry.owner(code) for code in lists}
    less = create_app(
        replace(assembly, disabled_modules=assembly.disabled_modules | gone)
    )
    pages_off, lists_off = _offered(less)
    kept = {page for page in pages if page[0] not in away}
    still = sorted(name for owner, name in pages_off if owner in away)
    still += sorted(code for code in lists_off if owners.get(code) in away)
    lost = sorted(name for _, name in kept - pages_off)
    lost += sorted(c for c in lists - lists_off if owners[c] not in away)
    if case["kind"] == "again":
        pages_back, lists_back = _offered(create_app(assembly))
        lost += sorted(name for _, name in pages - pages_back)
        lost += sorted(lists - lists_back)
    return {"still_offered": still, "lost": lost}


def _put_off(case: dict[str, Any]) -> None:
    """The whole app composed without these (``again``: and whole after), and
    nothing compared: what is offered is the composition test's to judge."""
    from dotmac_kernel import create_app

    assembly = importlib.import_module("app.example.assembly").assembly
    again = case["kind"] == "again"
    if again:  # whole, without, whole: the order the composition test has
        create_app(assembly)
    gone = set(case["off"])
    create_app(replace(assembly, disabled_modules=assembly.disabled_modules | gone))
    if again:
        create_app(assembly)


def load(listing: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    """Put the set together and say what it needed that it does not hold."""
    from composition_parts import build, install_watch

    watch = None
    offered: dict[str, list[str]] = {"still_offered": [], "lost": []}
    try:
        if case["kind"] == "all":
            from dotmac_kernel.module_choice import assume_released_when_unread

            # no database here: nobody's choice of modules to read
            assume_released_when_unread()
            importlib.import_module("app.example.main")
        elif case["kind"] in ("off", "again"):
            if case.get("put_only"):
                _put_off(case)
            else:
                offered = _off(case)
        else:
            watch = install_watch(listing["packages"], case)
            build(listing, case, watch)
        _ledger()
        error = None
    except BaseException as failed:  # every failure is a result
        here = [
            frame
            for frame in traceback.extract_tb(failed.__traceback__)
            if frame.filename.startswith(str(ROOT))
            and "/tests/composition_" not in frame.filename
        ]
        error = {
            "type": type(failed).__name__,
            "message": str(failed)[:600],
            "file": str(Path(here[-1].filename).relative_to(ROOT)) if here else "",
            "line": here[-1].lineno if here else 0,
        }
    return {
        "error": error,
        "offered": offered,
        "imports": sorted(watch.seen.values(), key=lambda s: s["package"])
        if watch
        else [],
    }


def why_not(said: dict[str, Any]) -> str:
    """Why a set was not put together; empty where it was: composing it raised
    nothing, and the app itself asked for no package the set lacks."""
    if said["error"]:
        return "{type}: {message} ({file}:{line})".format(**said["error"])[:300]
    if direct := [i["package"] for i in said["imports"] if not i["through"]]:
        return f"the app asks for what the set lacks: {', '.join(direct)}"[:300]
    return ""


def _child(*words: str, feed: str | None = None) -> dict[str, Any] | str:
    """A run of this file in a process of its own, as the test makes it; the
    words of what went wrong where it gave no answer."""
    nowhere = "postgresql+psycopg://x:x@127.0.0.1:1/x"
    paths = [ROOT / "tests", ROOT, *sorted(ROOT.glob("packages/*/src"))]
    env = {
        **os.environ,
        "DATABASE_URL": nowhere,
        "PLATFORM_DATABASE_URL": nowhere,
        "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        "PYTHONPATH": os.pathsep.join(str(p) for p in paths),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(Path(__file__).resolve()), *words],
        cwd=ROOT,
        env=env,
        input=feed,
        capture_output=True,
        text=True,
        timeout=1200,
        check=False,
    )
    if done.returncode:
        return f"no answer: {done.stderr[-300:]}"
    return dict(json.loads(done.stdout.strip().splitlines()[-1]))


def together(out: Path, side_by_side: int) -> None:
    listing = _child("--unbuilt", "list")
    if isinstance(listing, str):
        raise SystemExit(listing)
    cases = listing.pop("cases")
    distinct = {set_key(c): c for c in cases if not c["reason"]}

    def one(case: dict[str, Any]) -> str:
        feed = json.dumps({"listed": listing, "case": {**case, "put_only": True}})
        said = _child("--unbuilt", "load", feed=feed)
        return said if isinstance(said, str) else why_not(said)

    head = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    found: dict[str, str] = {}
    with ThreadPoolExecutor(side_by_side) as pool:
        for key, why in zip(distinct, pool.map(one, distinct.values()), strict=True):
            found[key] = why
            # written as it goes: a stopped run counts what it looked at
            sets = {
                k: {"name": distinct[k]["name"], "why": w} for k, w in found.items()
            }
            out.write_text(json.dumps({"commit": head, "sets": sets}), "utf-8")
            line = f"{len(found)}/{len(distinct)} {distinct[key]['name']}: "
            print(line + (why or "put together"), file=sys.stderr, flush=True)
    started = sum(1 for why in found.values() if not why)
    print(f"{started} of {len(found)} sets put together")


def configurations(side_by_side: int = 3) -> None:
    """The table of FC01 to FC12: what each is, and what it still misses. Printed
    from what this checkout composes; nothing is listed as expected to fail."""
    listing = _child("--unbuilt", "list")
    if isinstance(listing, str):
        raise SystemExit(listing)
    every = listing.pop("cases")
    cases = [c for c in every if c["name"].startswith("configuration:FC")]

    def one(case: dict[str, Any]) -> tuple[str, list[str]]:
        feed = json.dumps({"listed": listing, "case": case})
        said = _child("--unbuilt", "load", feed=feed)
        if isinstance(said, str):
            return said, []
        through = [
            f"{i['package']} (by {i['through']})"
            for i in said["imports"]
            if i["through"]
        ]
        return why_not(said), through

    with ThreadPoolExecutor(side_by_side) as pool:
        found = list(pool.map(one, cases))
    print("| Set | Says | Pulled in beside | Does not load | Asked, not held | Road |")
    print("|---|---|---|---|---|---|")
    # the set of the kernel case is in every set
    always = next(set(c["modules"]) for c in every if c["kind"] == "kernel")
    for case, (why, through) in zip(cases, found, strict=True):
        name = case["name"].partition(":")[2]
        said = case["focus"]
        beside = sorted(set(case["modules"]) - set(said) - always)
        cells = (
            name,
            ", ".join(said),
            ", ".join(beside) or "-",
            (case["reason"] or why or "-").replace("\n", " ").replace("|", "/"),
            "; ".join(through) or "-",
            ", ".join(_roads(name.partition("-")[0])) or "no case",
        )
        print("| " + " | ".join(cells) + " |")


def _roads(code: str) -> list[str]:
    """The scenario files that say they walk this set's road."""
    said = f'CONFIGURATION = "{code}"'
    return sorted(
        path.name
        for path in (ROOT / "tests" / "scenarios").glob("test_*.py")
        if said in path.read_text("utf-8").splitlines()
    )


def main(argv: list[str]) -> None:
    logging.disable(logging.CRITICAL)
    if argv[0] == "--unbuilt":
        # as the register: a compiled part not built here is stood in for, and
        # a built one is always the one loaded
        sys.path.insert(0, str(ROOT))
        from scripts.relationship_register import _stand_in_compiled_parts

        _stand_in_compiled_parts()
        argv = argv[1:]
    what = argv[0]
    if what == "together":
        together(Path(argv[1]).resolve(), int(argv[2]) if len(argv) > 2 else 4)
        return
    if what == "configurations":
        configurations()
        return
    if what == "list":
        print(json.dumps(listed()))
        return
    asked = json.loads(sys.stdin.read())
    print(json.dumps(load(asked["listed"], asked["case"])))


if __name__ == "__main__":
    main(sys.argv[1:])
