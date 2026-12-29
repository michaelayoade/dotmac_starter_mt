"""The relationship page and the twelve figures, from the loaded example app.

``module_catalog.py --relationships`` and ``--figures`` call this; it is the one
option of the catalogue that imports the application.

**Declared**: its definition or its module's manifest says it, the other module
included. **Specified**: its contract has every answer that applies.
**Accepted**: a recorded yes to this very contract.

What proves a relationship is said per kind of proof, side by side, never added
up. **General**: a shared case fits it, both ends can be made, and the case
expects what the contract says. **Own**: a case of its own, registered as an
object (a `Scene`); a word in a test file is none. **Used**: a run noted that it
really ran. **None**: nothing does. A case that only reads a declaration back
counts nowhere, and a shared row that is the column of a link is counted as that
link. Its state is one of: *waits for a maker*, *written*, *no record met in the
run*, *failed*, *passed so far: <properties>*, *passed* (every property that
applies to its kind), or *none*. None of them follows from a helper file being
there.

The sets of modules are the ones ``tests/composition_case.py`` lists, one line
per kind of set; a set that does not apply is apart, and a set that is the same
as another one is counted once, as the test runs it. A written set is written to
start together, and no more.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.abc
import importlib.util
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "RELATIONSHIPS.md"
#: ``{"<id>": {"by": ..., "on": ..., "contract": ...}}``: each recorded yes.
YESES = ROOT / "docs" / "relationships_accepted.json"
_NOT_RUN = "not run"
#: The states, in the order they are counted.
WAITS, NONE_STATE = "waits for a maker", "none"
STATES = (NONE_STATE, WAITS, "written", "no record met in the run", "failed", "passed")
SO_FAR = "passed so far: "
#: The property of the plan each shared case proves, by the kind of relationship.
_GENERAL = {"related": "list"}
#: What section 2 of the plan asks of a kind before it has passed. A kind that
#: isn't here is never passed.
_APPLIES = {
    **dict.fromkeys(("link", "child", "details", "shared"), "G1 G2 G3 G4"),
    **dict.fromkeys(("check", "entry"), "G3 G5"),
    **dict.fromkeys(("record_button", "report"), "G4 G6"),
    **dict.fromkeys(("event", "application"), "G9"),
    "related": "G2 G3 G4",
    "bookkeeping_rule": "G7",
    "action": "G8",
}
_KEYED = ("link", "child", "details", "shared")


class _Unbuilt(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """A module's compiled part that is not built here: the page only needs the
    import. Asked last, so a built one is always the one loaded."""

    def find_spec(self, name: str, path: Any, target: Any = None) -> Any:
        if name.startswith("dotmac_") and name.endswith("._native"):
            return importlib.util.spec_from_loader(name, self)
        return None

    def create_module(self, spec: Any) -> Any:
        return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

    def exec_module(self, module: Any) -> None:
        return None


def _stand_in_compiled_parts() -> None:
    sys.meta_path.append(_Unbuilt())


def _app() -> Any:
    """The example assembly. Importing it opens nothing; the addresses only
    have to be readable."""
    for name in ("DATABASE_URL", "PLATFORM_DATABASE_URL"):
        if not os.environ.get(name):
            os.environ[name] = "postgresql+psycopg://x:x@127.0.0.1:1/x"
    # made up, and read on import: a list's cursor is signed with it
    if not os.environ.get("SESSION_HASH_SECRET"):
        os.environ["SESSION_HASH_SECRET"] = "counted-not-run-" * 3
    sys.path.insert(0, str(ROOT))
    _stand_in_compiled_parts()
    from app.example.assembly import assembly

    return assembly


def _git(*words: str) -> str:
    return subprocess.run(
        ["git", *words], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()


def _run(results: Path | None) -> dict[str, Any] | None:
    """A result file of this very commit; ``None``: not run. The file:
    ``{"commit": "<sha>", "passed": ["<id>", ...], "failed": [...],
    "no_record": [...], "used": [...]}``. A tree with changes is no commit's, so
    nothing of it has run."""
    if results is None or not results.is_file():
        return None
    head = _git("rev-parse", "HEAD")
    pages = (
        ":!docs/RELATIONSHIPS.md",
        ":!docs/JOURNEYS.md",
        ":!docs/COMPONENTS.md",
    )
    if _git("status", "--porcelain", "--", ".", *pages):
        return None
    said = json.loads(results.read_text("utf-8"))
    if not head or said.get("commit") != head:
        return None
    return said


def unrecorded(
    data: dict[str, Any], said: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """(relationships, journey scenarios) the tree holds and the run does not
    speak for: a relationship in no result, a scenario that was skipped or is
    neither passed nor failed. Every relationship has a test of its own that
    records at least "no record", so one that is absent did not run."""
    held = {one["id"] for one in said.get("results", ())}
    told = [*said.get("passed", ()), *said.get("failed", ())]
    skipped = list(said.get("skipped", ()))
    scenarios = {s.id for j in data["journeys"]["journeys"] for s in j.scenarios}
    return (
        sorted(r.id for r in data["relationships"] if r.id not in held),
        sorted(
            name
            for name in scenarios
            if _among(name, skipped) or not _among(name, told)
        ),
    )


def _among(name: str, ids: list[str]) -> bool:
    """A scenario, or a case of it."""
    return any(one == name or one.startswith(f"{name}[") for one in ids)


def pages_exit(
    relationships: list[str], scenarios: list[str], *, scenarios_required: bool
) -> int:
    """The pages step is red for a relationship nothing speaks for and, where a
    whole run is registered, for such a scenario."""
    return 2 if relationships or (scenarios_required and scenarios) else 0


def _ids(said: dict[str, Any] | None, key: str) -> frozenset[str] | None:
    """The ids of one list of the result file; ``None``: not run."""
    return None if said is None else frozenset(said.get(key, ()))


def _said_in(source: Path) -> dict[str, list[str]]:
    """Module code to where a manifest of this package names it: ``dependencies``
    or ``works_with``."""
    from scripts.module_edges import _trees, manifest_values

    out: dict[str, list[str]] = {}
    names = ("dependencies", "tenant_dependencies", "works_with")
    for path, tree in _trees(source):
        for name, code, line in manifest_values(tree, names):
            where = f"{path.relative_to(source)}:{line} ({name})"
            out.setdefault(code, []).append(where)
    return out


def unread_links(composed: Any) -> list[str]:
    """The link files of the packages whose declarations weren't read: no owner
    names them in ``links`` for this composition and the app doesn't list them."""
    from scripts.module_edges import _links

    held = {id(m) for m in composed if m.joins}
    read = {
        Path(module.__file__).resolve()
        for module in list(sys.modules.values())
        if getattr(module, "__file__", None)
        and any(id(value) in held for value in list(vars(module).values()))
    }
    return sorted(
        str(path.relative_to(ROOT))
        for source in ROOT.glob("packages/*/src/*")
        if source.is_dir()
        for path in _links(source)
        if path.resolve() not in read
    )


def dependency_findings(found: Any) -> list[str]:
    """One line per undeclared pair of modules, by the import rule's own count:
    the files, where the module is named, and the repair for its owner."""
    pairs: dict[tuple[str, str], set[str]] = {}
    for breach in found:
        inside = breach.file.split("/src/", 1)[1]
        pairs.setdefault((breach.owner, breach.imports), set()).add(inside)
    lines = []
    for (package, wanted), files in sorted(pairs.items()):
        source = ROOT / "packages" / package.replace("_", "-") / "src" / package
        where = sorted(_said_in(source).get(wanted.removeprefix("dotmac_"), ()))
        needed = [w for w in where if "(works_with)" not in w]
        if needed:
            repair = (
                f"declared at {', '.join(needed)}, which does not cover these "
                "files; the owner makes them a link or a partner"
            )
        elif where:
            repair = (
                f"named only as an optional partner ({where[0]}); the owner makes "
                "it a link or a point, or declares a dependency"
            )
        else:
            repair = "no manifest names it: the owner declares it or drops the import"
        named = ", ".join(f"`{f}`" for f in sorted(files))
        lines.append(f"- `{package}` imports `{wanted}` in {named}: {repair}.")
    return lines


def fingerprint(name: str, contract: dict[str, str]) -> str:
    """Of what a yes was said to: a changed contract needs a new one."""
    said = "|".join((name, *contract.values()))
    return hashlib.sha256(said.encode()).hexdigest()[:12]


def _accepted(prints: dict[str, str], found: Any = ()) -> frozenset[str]:
    """A yes counts when one clean, compared run of this very tree proved every
    property that applies, and it is whole (``component_register.Bench``)."""
    if not YESES.is_file():
        return frozenset()
    from scripts import component_register, test_levels

    said = json.loads(YESES.read_text("utf-8"))
    rows = [r for r in found if r.id in said and r.id in prints]
    if not rows:
        return frozenset()
    table = component_register.bench(ROOT)
    test = component_register.OF_RELATIONSHIP.split("::", 1)[0]
    application = test_levels.configuration_of(test, ROOT)
    return frozenset(
        r.id
        for r in rows
        if not table.judge(
            r.id,
            said[r.id],
            prints[r.id],
            application,
            component_register.proves_relationship(
                r.id, set(_APPLIES.get(r.sort or r.type, "").split())
            ),
        )[0]
    )


def _reads_back(row: Any) -> bool:
    """The shared case of this one only reads the list of declarations."""
    return row.sort in ("record_button", "report") or (
        row.sort == "added_fields" and row.source.endswith(".fields")
    )


def _cannot_be_made(row: Any) -> str:
    """Why an end of the relationship can't be made by the kit; empty if both
    can. An extension's record is made on its owner's page only."""
    from dotmac_kernel.testing import samples

    ends = (row.target,) if row.type == "extension" else (row.source, row.target)
    for end in ends:
        item = samples.resource_of_kind(end.rpartition(".")[2])
        if item is not None and (why := samples.cannot_make(item)):
            return f"{end}: {why}"
    return ""


def _scenes(manifests: Any) -> frozenset[str]:
    """The relationships with a case of their own, registered as the run
    registers it."""
    from tests import every_kind_samples, every_kind_scenes

    every_kind_samples.register()
    every_kind_scenes.register(manifests)
    return _registered()


def _registered() -> frozenset[str]:
    """The same, where the run has registered them already."""
    from dotmac_kernel.testing import case_results, relationship_conformance

    declared = (r for one in case_results.load_own_cases() for r in one.relationships)
    return frozenset(relationship_conformance._SCENES) | frozenset(declared)


def _link_of(found: Any) -> dict[str, str]:
    """A shared row that is the column of a link, to that link."""
    links = {(r.source, r.column, r.target): r.id for r in found if r.type == "link"}
    return {
        r.id: links[key]
        for r in found
        if r.type == "shared" and (key := (r.source, r.column, r.target)) in links
    }


def given(found: Any, manifests: Any) -> dict[str, dict[str, str]]:
    """What the register gives each relationship, for the run that has
    registered the samples and scenes: the same standing the page shows."""
    from scripts.relationship_contract import Declared, contract

    declarations = Declared(manifests)
    contracts = {r.id: contract(r, declarations) for r in found}
    return standing(found, manifests, contracts, _registered(), None)


def no_case(row: Any, manifests: Any) -> str:
    """Why the shared cases of ``row`` could not pass whatever the product does;
    empty where they can. A missing scene is told by the cases themselves. A
    declaration read back is run: it can fail."""
    from dotmac_kernel.testing.relationship_conformance import shape_of

    how, why = shape_of(row, manifests)
    if how == "none":
        return why
    if how == "definition" and not _reads_back(row):
        return _cannot_be_made(row)
    return ""


def standing(
    found: Any,
    manifests: Any,
    contracts: dict[str, dict[str, str]],
    own: frozenset[str],
    said: dict[str, Any] | None,
) -> dict[str, dict[str, str]]:
    """Per relationship: ``general`` (the property its shared case proves),
    ``own``, ``used``, ``state``, ``why`` it has none, and ``link`` where it is
    counted as that link."""
    from dotmac_kernel.testing.relationship_conformance import (
        removal_unjudged,
        shape_of,
    )

    from scripts.relationship_contract import NOT_SAID

    shared = (ROOT / "tests" / "test_every_kind.py").is_file()
    passed, failed = _ids(said, "passed"), _ids(said, "failed")
    unmet, used = _ids(said, "no_record"), _ids(said, "used")
    proven: dict[str, set[str]] = {}
    for one in (said or {}).get("results", ()):
        if one["outcome"] == "passed" and one["property"]:
            proven.setdefault(one["id"], set()).add(one["property"])
    out: dict[str, dict[str, str]] = {}
    for row in found:
        how, why = shape_of(row, manifests)
        general, waits = "", ""
        if how == "definition" and shared:
            expected = contracts[row.id]["deletion"]
            if _reads_back(row):
                why = "only the declaration is read back"
            elif waits := _cannot_be_made(row):
                why = waits
            elif row.type in _KEYED and (said_why := removal_unjudged(row)):
                why = said_why
            elif row.type in _KEYED and expected == NOT_SAID:
                why = "nothing says what removing the other does"
            else:
                general = _GENERAL.get(row.type, "G1")
        mine = "scene" if row.id in own else ""
        if passed is None:
            state = ""
        elif row.id in (failed or ()):
            state = "failed"
        elif row.id in (unmet or ()):
            state = "no record met in the run"
        elif row.id in passed and (general or mine) and row.id in proven:
            needed = set(_APPLIES.get(row.sort or row.type, "").split())
            whole = needed and needed <= proven[row.id]
            state = "passed" if whole else SO_FAR + ", ".join(sorted(proven[row.id]))
        else:
            state = ""
        if not state:
            state = "written" if general or mine else WAITS if waits else NONE_STATE
        out[row.id] = {
            "general": general,
            "own": mine,
            # nothing measures use yet: an empty list says as little as no file
            "used": _NOT_RUN if not used else "yes" if row.id in used else "no",
            "state": state,
            "why": why,
            "link": "",
        }
    for shared_row, link in _link_of(found).items():
        out[shared_row] = {**out[link], "link": link}
    return out


#: A box nothing answers on an empty database, as the kit says it.
_EMPTY = "an asked choice needs a sample"


class _NoRows:
    """What a query of an empty database answers."""

    def __iter__(self) -> Any:
        return iter(())

    def all(self) -> list[Any]:
        return []

    def first(self) -> None:
        return None

    def mappings(self) -> _NoRows:
        return self

    one_or_none = first
    scalars = tuples = unique = mappings


class _EmptyDatabase:
    """The session of a database that holds nothing and saves nothing."""

    def __init__(self) -> None:
        self.info: dict[str, Any] = {}

    def get_transaction(self) -> None:
        return None

    def get_bind(self, *args: Any, **kwargs: Any) -> Any:
        from sqlalchemy.dialects import postgresql

        return SimpleNamespace(dialect=postgresql.dialect())

    def get(self, *args: Any, **kwargs: Any) -> None:
        return None

    scalar = get

    def scalars(self, *args: Any, **kwargs: Any) -> _NoRows:
        return _NoRows()

    execute = scalars


def _offered_to_the_person(
    found: Any, proofs: Any
) -> tuple[dict[str, str], dict[str, str | None]]:
    """Per relationship with a general case: why the New it presses is not
    offered to the kit's person with all it needs; empty where it is. Then,
    apart, per relationship with a case of its own: the same of the record it
    starts from; None where its name says none (not looked at)."""
    from dotmac_kernel import create_app
    from dotmac_kernel.lists import ListContext
    from dotmac_kernel.testing.relationship_conformance import (
        cannot_start,
        cannot_start_from,
    )

    from app.example.assembly import assembly

    create_app(assembly)  # the data objects the link boxes read
    organisation, person = uuid4(), uuid4()

    def context(rights: frozenset[str]) -> Any:
        return ListContext(
            db=_EmptyDatabase(),  # type: ignore[arg-type]
            tenant_id=organisation,
            actor=None,
            actor_id=str(person),
            now=datetime.now(UTC),
            permissions=rights,
            audience="staff",
        )

    counted = [row for row in found if not proofs[row.id]["link"]]
    return (
        {
            row.id: cannot_start(row, context)
            for row in counted
            if proofs[row.id]["general"]
        },
        {
            row.id: cannot_start_from(row, context)
            for row in counted
            if proofs[row.id]["own"]
        },
    )


def _waits_where_empty(proofs: dict[str, Any], offered: dict[str, str]) -> None:
    """A relationship that starts from a choice nothing fills, and has no
    sample, is not written: it waits for a maker."""
    for name, held in proofs.items():
        why = offered.get(held["link"] or name, "")
        if why.endswith(_EMPTY) and held["state"] == "written" and not held["own"]:
            proofs[name] = {**held, "general": "", "state": WAITS, "why": why}


def _sets(together: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Per kind of set: how many, written, same as another, not applicable, not
    made, and able to start. The list is the one the composition tests run, and
    one set is one set as they count it. A set that holds a module nobody can
    make again from the app's files is not made. Able to start: that set was put
    together at this commit (``together``), else not counted."""
    sys.path.insert(0, str(ROOT / "tests"))
    from composition_case import listed, set_key
    from dotmac_kernel.testing.compositions import (
        KINDS,
        Composition,
        does_not_apply,
    )

    listing = listed()
    if not (ROOT / "tests" / "test_compositions.py").is_file():
        raise ValueError("no test of the sets: none would be written")
    unread = set(listing["unread"])
    seen: set[str] = set()
    counted = ("sets", "written", "same", "apart", "not")
    out = {kind: dict.fromkeys(counted, 0) for kind in KINDS}
    put = None if together is None else together["sets"]
    for held in out.values():
        held["able"] = None if put is None else 0
        held["unseen"] = 0
    for raw in listing["cases"]:
        case = Composition(**raw)
        held = out[case.kind]
        held["sets"] += 1
        if does_not_apply(case):
            held["apart"] += 1
        elif case.reason or unread & set(case.modules):
            held["not"] += 1
        elif (key := set_key(raw)) in seen:
            held["same"] += 1
        else:
            seen.add(key)
            held["written"] += 1
            if put is None or key not in put:
                held["unseen"] += 1
            elif not put[key]["why"]:
                held["able"] += 1
    return out


def _numbers(node: ast.expr | None, named: dict[str, ast.expr]) -> set[int | str]:
    """A set of numbers and check codes written as one, or a module's constant
    that is."""
    if isinstance(node, ast.Name):
        node = named.get(node.id)
    try:
        said = ast.literal_eval(node) if node is not None else ()
    except ValueError:
        return set()
    return {n for n in said if isinstance(n, int | str)}


def _asked(call: ast.Call, named: dict[str, ast.expr]) -> set[int | str]:
    """The checks one call of the kit asks by number. `play` compares the money
    rows for a repeat and another company and breaks each money step once; the
    every-write helper breaks and presses again."""
    name = getattr(call.func, "id", getattr(call.func, "attr", ""))
    given = {k.arg: k.value for k in call.keywords}
    if name == "assert_money_whole":
        return _numbers(given.get("expected"), named)
    if name == "play":
        return _numbers(given.get("answered"), named) | {5, 10, 11}
    if name in {"assert_nothing_left", "broken_off"}:
        return {5, 10}
    return set()


def money_cases(root: Path = ROOT) -> dict[str, frozenset[int | str]]:
    """Every case that calls a money check through the kit, with the numbers it
    asks. Read from the source, itself and through the functions of its own file:
    a call says the case asks, never that anything ran."""
    found: dict[str, frozenset[int | str]] = {}
    files = [*root.glob("tests/**/test_*.py"), *root.glob("packages/*/tests/test_*.py")]
    for path in sorted(files):
        tree = ast.parse(path.read_text("utf-8"))
        named = {
            t.id: node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            for t in node.targets
            if isinstance(t, ast.Name)
        }
        functions = {
            node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        for name in functions:
            if not name.startswith("test_"):
                continue
            seen, waiting, numbers = set(), [name], set()
            while waiting:
                one = waiting.pop()
                if one in seen:
                    continue
                seen.add(one)
                for node in ast.walk(functions[one]):
                    if isinstance(node, ast.Call):
                        numbers |= _asked(node, named)
                    elif isinstance(node, ast.Name) and node.id in functions:
                        waiting.append(node.id)
            if numbers:
                found[f"{path.relative_to(root).as_posix()}::{name}"] = frozenset(
                    numbers
                )
    return found


def render_money(data: dict[str, Any]) -> list[str]:
    """Each of the twelve: there, asked by a case, run. Three things, apart."""
    cases = data["money_cases"]
    out = [
        "## Money checks",
        "",
        "Defined: a registered check or a helper answers the number. Called: a"
        " case asks for it through the kit. Executed: the register records no run"
        " of a money check. A number asked does not say that every module's own"
        " check looked: a check with none of the twelve numbers is asked only"
        " where a case names its code. A walk with `play` breaks each money step"
        " only at its first write, and only the cases of test_broken_off ask 10"
        " at every write.",
        "",
        "| Number | Check | Defined | Called by a case | Executed |",
        "|---|---|---|---|---|",
    ]
    for number, words in data["money_words"].items():
        defined = "yes" if number in data["money_defined"] else "no"
        calling = sum(1 for asked in cases.values() if number in asked)
        called = f"{calling} cases" if calling else "no"
        out.append(f"| {number} | {words} | {defined} | {called} | none |")
    out += ["", "| Case | Numbers and codes it asks |", "|---|---|"]
    for case, asked in cases.items():
        ordered = sorted(asked, key=lambda one: (isinstance(one, str), one))
        out.append(f"| `{case}` | {', '.join(map(str, ordered))} |")
    return out


def gather(results: Path | None = None, together: Path | None = None) -> dict[str, Any]:
    assembly = _app()  # first: it sets the addresses the kernel reads on import

    # the kernel's records without a module: the app factory imports them, so
    # the register must too, or it leaves out what every app has
    from dotmac_kernel import record_kinds as _record_kinds  # noqa: F401
    from dotmac_kernel.contributions import check_lets_see
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
    from dotmac_kernel.money_checks import money_checks
    from dotmac_kernel.relationships import (
        declared_kinds,
        fixed_kinds,
        relationships,
        silent_ids,
    )
    from dotmac_kernel.testing.money_checks import ASKED_BY_HELPER, TWELVE

    from scripts import import_rule, journey_register
    from scripts.relationship_contract import (
        LISTED,
        NOT_SAID,
        WORKED,
        Declared,
        contract,
        unnamed_reads,
    )

    breaches = import_rule.breaches(ROOT, import_rule.declared_modules(ROOT))[0]
    listed = [
        m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
        for m in assembly.modules
    ]
    # with the links the modules own, as a start composes them: what a link
    # declares is part of the register like what a module declares
    app = SimpleNamespace(modules=ModuleRegistry._with_links(listed))
    found = relationships(app)
    check_lets_see(app.modules)  # the register refuses what the start refuses
    metadata = Tenant.__table__.metadata  # type: ignore[attr-defined]
    if unnamed := unnamed_reads(metadata.tables):
        raise ValueError("; ".join(unnamed))
    silent = silent_ids(app, metadata)
    declarations = Declared(app.modules)
    contracts = {r.id: contract(r, declarations) for r in found}
    declared = frozenset(r.id for r in found if r.need not in ("", "undeclared"))
    specified = frozenset(
        r.id
        for r in found
        if r.id in declared
        and not any(
            v == NOT_SAID or v.startswith((WORKED, LISTED))
            for v in contracts[r.id].values()
        )
    )
    tables = sum(len(getattr(m, "tables", ())) for m in app.modules)
    ids = sum(
        1
        for m in app.modules
        for name in getattr(m, "tables", ())
        for table in metadata.tables.values()
        if table.name == name
        and table.schema == f"mod_{getattr(m, 'short_code', None)}"
        for column in table.columns
        if type(column.type).__name__ == "Uuid"
        and column.name not in {"id", "tenant_id"}
    )
    from scripts.lifecycle_register import lifecycle_rows

    # read straight from the packages: the catalogue refuses a whole tree for
    # one manifest it can't parse, and a figure should still be there
    packages = sorted(p for p in (ROOT / "packages").iterdir() if p.is_dir())
    classed = sum(
        1
        for p in packages
        if (p / "EXTRACTION.toml").is_file()
        and "classification" in (p / "EXTRACTION.toml").read_text("utf-8")
    )
    # the numbers of the twelve that a registered check or a helper answers
    answered = {c.number for c in money_checks() if not c.informs} | ASKED_BY_HELPER
    defined = frozenset(answered & set(TWELVE))
    cases = money_cases()
    run = _run(results)
    proofs = standing(found, app.modules, contracts, _scenes(app.modules), run)
    put = _run(together)
    sets = _sets(put)
    offered, own_offered = _offered_to_the_person(found, proofs)
    _waits_where_empty(proofs, offered)
    return {
        "offered": offered,
        "own_offered": own_offered,
        "not_started": {}
        if put is None
        else {s["name"]: s["why"] for s in put["sets"].values() if s["why"]},
        "links": (
            sum(1 for m in app.modules if m.joins),
            ModuleRegistry._left_out(app.modules),
            unread_links(app.modules),
        ),
        "lifecycle": lifecycle_rows(declarations),
        "relationships": found,
        "manifests": app.modules,
        "declared": declared,
        "specified": specified,
        "standing": proofs,
        # a row counted as its link is not counted again
        "written": frozenset(
            name
            for name, p in proofs.items()
            if (p["general"] or p["own"]) and not p["link"]
        ),
        "passed": None
        if run is None
        else frozenset(n for n, p in proofs.items() if p["state"] == "passed"),
        "accepted": _accepted(
            {name: fingerprint(name, said) for name, said in contracts.items()},
            found,
        ),
        "contracts": contracts,
        "silent": silent,
        "silent_total": sum(len(v) for v in silent.values()),
        "ids": ids,
        "fixed": fixed_kinds(),
        "undeclared": sorted({(b.owner, b.imports) for b in breaches}),
        "findings": dependency_findings(breaches),
        "modules": (classed, len(packages)),
        "definitions": (len(declared_kinds()), tables),
        "sets": sets,
        "combinations": sum(s["sets"] - s["apart"] - s["same"] for s in sets.values()),
        # a case that will skip is not covered
        "compositions_written": sum(s["written"] for s in sets.values()),
        "compositions_able": None
        if put is None
        else sum(s["able"] for s in sets.values()),
        "journeys": journey_register.gather(ROOT, run),
        "money_words": dict(TWELVE),
        "money_defined": defined,
        "money_cases": cases,
    }


def figure_rows(data: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """Name, target, written, passed."""
    total = len(data["relationships"])
    passed = data["passed"]
    proofs = data["standing"]
    counted = [p for p in proofs.values() if not p["link"]]
    links = total - len(counted)

    def of(held: Any) -> str:
        said = f"{sum(1 for p in counted if held(p))} of {total}"
        return f"{said} ({links} more are counted as their link)"

    ran = _NOT_RUN if passed is None else of(lambda p: p["state"] == "passed")
    used = (
        _NOT_RUN
        if all(p["used"] == _NOT_RUN for p in counted)
        else of(lambda p: p["used"] == "yes")
    )
    able = sum(1 for why in data["offered"].values() if not why)
    put = data["compositions_able"]
    own = data["own_offered"].values()
    own_able = sum(1 for why in own if why == "")
    own_unseen = sum(1 for why in own if why is None)
    classified, modules = data["modules"]
    kinds, tables = data["definitions"]
    said = data["ids"] - data["silent_total"]
    from scripts import journey_register

    groups = [name for name, _ in journey_register.GROUPS]
    # five figures, never one; what is read from code stands under Written
    called = frozenset().union(*data["money_cases"].values())
    journeys = []
    for name, held in journey_register.figures(data["journeys"]):
        each = " · ".join(f"{g} {n}" for g, n in zip(groups, held, strict=True))
        is_run = name == "Executed"
        columns = ("-", each) if is_run else (each, "-")
        journeys.append((f"Journeys: {name.lower()}", "-", *columns))
    return [
        ("Modules classified", "all", f"{classified} of {modules}", "-"),
        ("Record definitions", "all", f"{kinds} for {tables} module tables", "-"),
        ("Id columns that say what they are", "all", f"{said} of {data['ids']}", "-"),
        ("Undeclared module dependencies", "0", str(len(data["undeclared"])), "-"),
        (
            "Relationships with a general case",
            "all",
            of(lambda p: p["general"]),
            ran,
        ),
        ("Relationships able to start", "all", f"{able} of {total}", "-"),
        ("Relationships with their own case", "-", of(lambda p: p["own"]), ran),
        (
            "Own cases whose starting record can be made",
            "all",
            f"{own_able} of {len(own)} ({own_unseen} not looked at)",
            "-",
        ),
        ("Relationships used in a run", "all", "-", used),
        (
            "Relationships with no case",
            "0",
            of(lambda p: not p["general"] and not p["own"]),
            "-",
        ),
        (
            "Module compositions",
            "all",
            f"{data['compositions_written']} of {data['combinations']}"
            " different sets written",
            _NOT_RUN,
        ),
        (
            "Module compositions able to start",
            "all",
            "not put together at this commit"
            if put is None
            else f"{put} of {data['combinations']} different sets"
            f" ({sum(s['unseen'] for s in data['sets'].values())} not looked at)",
            "-",
        ),
        ("Shared behaviour", "all", "not measured", _NOT_RUN),
        ("Old application tests carried in", "0", "not measurable from code", "-"),
        *journeys,
        ("Money checks", "12", f"{len(data['money_defined'])} of 12 defined", "-"),
        (
            "Money checks: called by a case",
            "12",
            f"{len(data['money_defined'] & called)} of 12",
            "-",
        ),
        ("Money checks: executed", "12", "-", "none"),
        ("Access widened without a yes", "0", "not measured", "-"),
        ("Unexplained failures", "0", "not measured before testing", "-"),
    ]


def render_figures(data: dict[str, Any]) -> str:
    lines = ["| Figure | Target | Written | Passed |", "|---|---|---|---|"]
    lines += ["| " + " | ".join(row) + " |" for row in figure_rows(data)]
    return "\n".join(lines) + "\n"


def _count(rows: list[Any], held: Any) -> str:
    return str(sum(1 for r in rows if r.id in held))


def _proofs(data: dict[str, Any], rows: list[Any], which: str) -> str:
    """Rows counted once: a shared row of a link is the link's."""
    said = data["standing"]
    return str(sum(1 for r in rows if said[r.id][which] and not said[r.id]["link"]))


def _in_state(data: dict[str, Any], rows: list[Any], state: str) -> str:
    said = data["standing"]
    return str(
        sum(1 for r in rows if said[r.id]["state"] == state and not said[r.id]["link"])
    )


def render_sets(data: dict[str, Any]) -> list[str]:
    """One line per kind of set; what does not apply is apart."""
    out = [
        "## Sets of modules",
        "",
        "Written means written to start together: loaded, not switched on a"
        " database. The six money scenarios are no sets and are counted nowhere"
        " until J9 ties them to walks.",
        "",
        "| Set | Sets | Written | Able to start | Not looked at "
        "| Same as another | Not made | Does not apply |",
        "|---|---|---|---|---|---|---|---|",
    ]
    out += [
        f"| {kind} | {s['sets']} | {s['written']} "
        f"| {'not counted' if s['able'] is None else s['able']} | {s['unseen']} "
        f"| {s['same']} | {s['not']} | {s['apart']} |"
        for kind, s in data["sets"].items()
    ]
    if data["not_started"]:
        out += [
            "",
            "### Sets not put together",
            "",
            "| Set | Why |",
            "|---|---|",
            *(
                f"| {name} | {_cell(why)} |"
                for name, why in sorted(data["not_started"].items())
            ),
        ]
    return out


def _cell(words: str) -> str:
    return " ".join(words.split()).replace("|", "/")


def render_able(data: dict[str, Any]) -> list[str]:
    """How "able to start" is counted, and why the others are not."""
    reasons = [(n, why) for n, why in data["offered"].items() if why]
    return [
        "## Able to start",
        "",
        "A figure of its own beside Written; neither says anything passed.",
        "",
        "- A relationship: the New its general case presses, and the New of every"
        " record it needs first, was offered (`offered()`) to the kit's person"
        " with every box it needs, on an empty database, nothing saved. Whether a"
        " made value passes a business rule, only a run tells.",
        "- A case of its own, counted apart: the New of the record it starts from"
        " was offered the same way. Its scene is not looked at, so this says it"
        " can begin, not that it runs.",
        "- A set not put together is counted as not looked at, never as able.",
        "- A set put together: composing it raised nothing and the app asked for"
        " no package the set lacks. Nothing else is asked of it, so this is not"
        " a test and nothing here is passed or proven.",
        "- A set: it was put together at this commit, in a process of its own:"
        " `python tests/composition_case.py together <file>`, then"
        " `scripts/module_catalog.py --relationships --together <file>`."
        " Compiled parts not built where it ran are stood in for.",
        "",
        f"{len(reasons)} relationships whose declaration asks for a general case"
        " are not able to start; those that start from an empty choice wait for"
        " a maker.",
        "",
        "| Relationship | Why |",
        "|---|---|",
        *(f"| {name} | {_cell(why)} |" for name, why in sorted(reasons)),
        "",
        "| Own case | Its starting record |",
        "|---|---|",
        *(
            f"| {name} | "
            + ("not looked at" if why is None else _cell(why) or "can be made")
            + " |"
            for name, why in sorted(data["own_offered"].items())
        ),
    ]


def render_states(data: dict[str, Any]) -> list[str]:
    """The five states of each kind of relationship, then of each module."""
    from dotmac_kernel.testing.relationship_conformance import PROVES

    passed = data["passed"]
    by_kind: dict[str, list[Any]] = {}
    by_module: dict[str, list[Any]] = {}
    for row in data["relationships"]:
        by_kind.setdefault(row.sort or row.type, []).append(row)
        by_module.setdefault(row.module, []).append(row)
    out = [
        "## Kinds of relationship",
        "",
        "| Kind | Its test must prove | Relationships | Declared | Specified "
        "| General | Own | Waits for a maker | None | Passed | Accepted |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for kind in PROVES:
        rows = by_kind.get(kind, [])
        ran = _NOT_RUN if passed is None else _in_state(data, rows, "passed")
        out.append(
            f"| {kind} | {PROVES[kind]} | {len(rows)} "
            f"| {_count(rows, data['declared'])} "
            f"| {_count(rows, data['specified'])} "
            f"| {_proofs(data, rows, 'general')} | {_proofs(data, rows, 'own')} "
            f"| {_in_state(data, rows, WAITS)} "
            f"| {_in_state(data, rows, NONE_STATE)} | {ran} "
            f"| {_count(rows, data['accepted'])} |"
        )
    out += [
        "",
        "## Per module",
        "",
        "| Module | Relationships | Declared | Specified | Written |",
        "|---|---|---|---|---|",
    ]
    out += [
        f"| {module} | {len(rows)} | {_count(rows, data['declared'])} "
        f"| {_count(rows, data['specified'])} | {_count(rows, data['written'])} |"
        for module, rows in sorted(by_module.items())
    ]
    return out


def render_let_out(manifests: Any) -> list[str]:
    """Each use of ``lets_see``, counted apart: every one is read by an access
    or money reviewer, or it becomes a list of exceptions."""
    # one giver may give one point twice: the fields tell its rows apart
    rows = sorted(
        (
            (m.code, given.point, given.lets_see)
            for m in manifests
            for given in m.contributions
            if given.lets_see is not None
        ),
        key=lambda row: (row[0], row[1], row[2].fields),
    )
    out = [
        "## What a module lets others show",
        "",
        f"{len(rows)} uses of `lets_see`. It grants nothing.",
        "",
        "| Giver | To | Fields | Kept by the asker | Why |",
        "|---|---|---|---|---|",
    ]
    out += [
        f"| {code} | {point} | {', '.join(said.fields)} "
        f"| {'yes' if said.kept else 'no'} | {said.why} |"
        for code, point, said in rows
    ]
    return out


def render_page(data: dict[str, Any]) -> str:
    from dotmac_kernel.testing.relationship_conformance import shape_of

    from scripts.capability_items import render_items, render_work
    from scripts.completeness_register import (
        completeness_rows,
        render_completeness,
        render_needed,
    )
    from scripts.lifecycle_register import render_lifecycle
    from scripts.relationship_contract import (
        FIELDS,
        LISTED,
        NOT_SAID,
        not_said,
        unanswered_by_owner,
        worked_out,
    )

    passed = data["passed"]
    silent = not_said(data["contracts"])
    worked = worked_out(data["contracts"])
    owners = unanswered_by_owner(
        data["contracts"], {r.id: r.module for r in data["relationships"]}
    )
    out = [
        "# Relationships between modules",
        "",
        "Generated by `scripts/module_catalog.py --relationships`. Don't edit.",
        "",
        "## Figures",
        "",
        render_figures(data),
        *render_work(data, NOT_SAID, LISTED),
        *render_items(data, NOT_SAID),
        *render_states(data),
        "",
        *render_money(data),
        "",
        *render_sets(data),
        "",
        *render_able(data),
        "",
        *render_let_out(data["manifests"]),
        "",
        "## Questions no declaration answers",
        "",
        "| Question | Not said | Worked out, not said by the owner |",
        "|---|---|---|",
        *(f"| {heading} | {count} | {worked[heading]} |" for heading, count in silent),
        "",
        "### Not said, per owner",
        "",
        "| Owner | " + " | ".join(heading for heading, _ in silent) + " |",
        "|" + "---|" * (len(silent) + 1),
        *(
            f"| {owner} | "
            + " | ".join(str(held.get(heading, 0)) for heading, _ in silent)
            + " |"
            for owner, held in sorted(owners.items())
            if held
        ),
        "",
        "## Register",
        "",
        "`not said`: nothing declares it. `-`: the question does not arise. "
        "`worked out from ...`: it follows for certain from what is named.",
        "",
        "| Relationship | Kind | "
        + " | ".join(heading for _, heading in FIELDS)
        + " | Case | General | Own | Used | State | Written | Passed |",
        "|" + "---|" * (len(FIELDS) + 9),
    ]
    for r in data["relationships"]:
        ran = _NOT_RUN if passed is None else ("yes" if r.id in passed else "no")
        said = data["contracts"][r.id]
        p = data["standing"][r.id]
        written = "yes" if r.id in data["written"] else "no"
        if p["link"]:
            written = "as its link"
        how, _ = shape_of(r, data["manifests"])
        if p["link"]:
            case = f"as `{p['link']}`"
        elif p["why"]:
            case = f"{how}: {p['why']}".replace("|", "/")
        else:
            case = "shared"
        out.append(
            f"| `{r.id}` | {r.sort or r.type} | "
            + " | ".join(said[name] for name, _ in FIELDS)
            + f" | {case} | {p['general'] or '-'} | {p['own'] or '-'} | {p['used']}"
            f" | {p['state']} | {written} | {ran} |"
        )
    out += [
        "",
        "## Records with steps that keep nothing open",
        "",
        "Every field is fixed after the first status. An owner either means it or"
        " adds `steps(open=...)`.",
        "",
    ]
    out += [f"- `{code}`" for code in data["fixed"]] or ["None."]
    out += ["", *render_lifecycle(*data["lifecycle"])]
    rows = completeness_rows(data)
    out += ["", *render_completeness(rows), *render_needed(rows)]
    read, left_out, unread = data["links"]
    out += [
        "",
        "## Links",
        "",
        f"{read} links are read. Not judged, because a module they join is not"
        " composed here, or nothing composes the link:",
        "",
    ]
    out += [
        f"- {' and '.join(joins)} (without {', '.join(missing)})"
        for joins, missing in sorted(left_out)
    ]
    out += [f"- {file}" for file in unread]
    if not left_out and not unread:
        out.append("None.")
    out += ["", "## Undeclared module dependencies", ""]
    out += data["findings"] or ["None."]
    out += [
        "",
        "## Id columns that say nothing",
        "",
        "Each needs `link`, `link_outside` or `reference(why=...)`.",
        "",
    ]
    out += [
        f"- **{module}** ({len(columns)}): " + ", ".join(f"`{c}`" for c in columns)
        for module, columns in sorted(data["silent"].items())
    ]
    return "\n".join(out) + "\n"
