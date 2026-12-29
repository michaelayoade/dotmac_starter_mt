"""The business journeys and what has been written, run and accepted for each.

``module_catalog.py --journeys`` writes ``docs/JOURNEYS.md`` from it, and the
relationship page takes its journey figures here. It reads the tests as text
(``ast``) and imports no application.

A scenario is a test function. It is tied to journeys by
``@pytest.mark.journey("E5", "J12")``, by a module ``pytestmark``, or by the
``marks=`` of a ``pytest.param``. ``part=True``: those journeys are only partly
covered. ``also=True``: they are walked again in another application; the walk
is listed and must pass, but says nothing of completeness, so by itself it
leaves a journey incomplete. Whether a scenario ends in ``Missing`` or names a
``gap(...)`` is read from the code it reaches, so a mark can't hide one.

A scenario that reaches a name the application doesn't declare stops there, or
gives a right nobody can hold, so its journeys are not written:
``walk_names.py`` looks the names up, in a program of its own, since that one
composes the application.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = "docs/inventories/journeys.json"
PAGE = "docs/JOURNEYS.md"
#: What the walk reader found in each walk, made by ``walk_presses.py --write``.
HONESTY = "docs/inventories/walk_honesty.json"
#: A part the owner decided for later, or left out, is said with
#: ``later(topic, what, decided=, paper=)`` (``journey.py``). It doesn't keep a
#: journey from being written, and those journeys are listed apart.
LATER = "[later, by decision] "
#: The only things so decided (27 December). Any other part is a ``gap``.
LATER_TOPICS = frozenset({"fair use", "staff chat", "scripts", "AI", "paused days"})
#: Journeys on the LATER and NOT NOW lists of journeys-order-20261227.md, agreed
#: by the owner: a walk of these alone may say ``later("journey", ...)``.
LATER_PAPER = "journeys-order-20261227.md"
LATER_JOURNEYS = frozenset(
    (
        "J5 J10 J23 J30 J42 J48 J50 J52 J58 J65 J66 J73 J74 "
        "E23 E26 E48 E52 E53 E73 E80 E83 E86 P2 P3 P4 P5 P8 P9 "
        "J12 J41 E9 E33"
    ).split()
)
#: What bars "honestly written": a protection replaced, a step beside the page,
#: and what the reader can't judge.
BARS = frozenset({"1", "8", "not judged"})
#: ``{"E5": {"by": "Codex", "model", "on", "contract", "run", "report",
#: "report_digest", "case_list", "cases": {"<the owner's case>": "accepted"}}}``:
#: each recorded yes; what each is held against: ``component_register.Bench``.
YESES = "docs/journeys_accepted.json"
SCENARIOS = "tests/scenarios"
NOT_RUN = "not run"
NONE = "no scenario"
INCOMPLETE = "incomplete"
WRITTEN = "written"
#: The groups the figures are kept apart by, and the letter of their ids.
GROUPS = (("ERP", "E"), ("Sub", "J"), ("Ours", "P"))


class JourneyError(ValueError):
    """A mark that says something the inventory doesn't have."""


@dataclass(frozen=True)
class Scenario:
    id: str
    path: str
    journeys: dict[str, bool]  # id -> only part of it
    #: What the code it reaches says is missing, each ``[owner] what``.
    gaps: tuple[str, ...]
    ends_missing: bool
    #: Parts decided for later, each with its day and paper.
    later: tuple[str, ...] = ()
    #: Names it or a helper of it gives that aren't declared.
    unknown: tuple[str, ...] = ()
    #: The ids it only walks again (``also=True``).
    again: frozenset[str] = frozenset()


@dataclass
class Journey:
    id: str
    title: str
    recorded_missing: str = ""
    recorded_owner: str = ""
    scenarios: list[Scenario] = field(default_factory=list)
    part: bool = False
    #: The known stops, as the inventory says them.
    stops: tuple[str, ...] = ()

    @property
    def state(self) -> str:
        if not self.scenarios:
            return NONE
        short = (
            self.part
            or all(self.id in s.again for s in self.scenarios)
            or any(s.ends_missing or s.gaps or s.unknown for s in self.scenarios)
        )
        return INCOMPLETE if short else WRITTEN


# ── Reading the code ────────────────────────────────────────────────────────


class _Module:
    def __init__(self, root: Path, path: Path) -> None:
        self.path = path.relative_to(root).as_posix()
        self.text = path.read_text("utf-8")
        self.tree = ast.parse(self.text, self.path)
        #: A name of the module to the statement that makes it.
        self.names: dict[str, ast.AST] = {}
        #: An imported name to (module, name there); ``""``: the module itself.
        self.imported: dict[str, tuple[str, str]] = {}
        for node in self.tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                self.names[node.name] = node
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                for target in targets:
                    if isinstance(target, ast.Name):
                        self.names[target.id] = node
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module == "tests.scenarios":
                for alias in node.names:
                    self.imported[alias.asname or alias.name] = (
                        f"{node.module}.{alias.name}",
                        "",
                    )
            elif node.module.startswith("tests.scenarios."):
                for alias in node.names:
                    self.imported[alias.asname or alias.name] = (
                        node.module,
                        alias.name,
                    )


class _Code:
    """The scenario modules, read once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.read: dict[Path, _Module] = {}

    def module(self, path: Path) -> _Module:
        if path not in self.read:
            self.read[path] = _Module(self.root, path)
        return self.read[path]

    def named(self, dotted: str) -> _Module | None:
        path = self.root / (dotted.replace(".", "/") + ".py")
        return self.module(path) if path.is_file() else None

    def reach(
        self, module: _Module, start: ast.AST, case: str = ""
    ) -> Iterator[ast.AST]:
        """``start`` and every module-level statement it names, and they name,
        through imports from ``tests.scenarios``. With ``case``, a module-level
        dict that has that key counts only for that entry."""
        seen: set[int] = set()
        waiting = [(module, start)]
        while waiting:
            held, node = waiting.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            if (
                case
                and isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Dict)
            ):
                for key, value in zip(node.value.keys, node.value.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == case:
                        node = value
            yield node
            for item in ast.walk(node):
                if isinstance(item, ast.Name):
                    if item.id in held.names:
                        waiting.append((held, held.names[item.id]))
                    elif item.id in held.imported:
                        where, there = held.imported[item.id]
                        other = self.named(where)
                        if other and there in other.names:
                            waiting.append((other, other.names[there]))
                elif isinstance(item, ast.Attribute) and isinstance(
                    item.value, ast.Name
                ):
                    where, there = held.imported.get(item.value.id, ("", "x"))
                    other = None if there else self.named(where)
                    if other and item.attr in other.names:
                        waiting.append((other, other.names[item.attr]))


def _is(node: ast.AST, name: str) -> bool:
    return (isinstance(node, ast.Name) and node.id == name) or (
        isinstance(node, ast.Attribute) and node.attr == name
    )


def _words(node: ast.AST) -> str:
    if isinstance(node, ast.Constant):
        return str(node.value)
    return ast.unparse(node)


def _unconditional_raises(node: ast.AST) -> Iterator[ast.Raise]:
    """``raise`` statements that don't stand under ``if``, ``try`` or
    ``match``: those are guards, not where a walk ends."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.If | ast.Try | ast.Match | ast.ClassDef):
            continue
        if isinstance(child, ast.Raise):
            yield child
        yield from _unconditional_raises(child)


def _missing(reached: Iterable[ast.AST]) -> tuple[tuple[str, ...], bool]:
    gaps: dict[str, None] = {}
    said: dict[str, None] = {}
    ends = False
    for node in reached:
        for item in ast.walk(node):
            if (
                isinstance(item, ast.Call)
                and _is(item.func, "gap")
                and len(item.args) == 2
            ):
                gaps[f"[{_words(item.args[0])}] {_words(item.args[1])}"] = None
        for raised in _unconditional_raises(node):
            exc = raised.exc
            if isinstance(exc, ast.Call) and _is(exc.func, "Missing"):
                ends = True
                if exc.args and isinstance(exc.args[0], ast.Constant):
                    said[str(exc.args[0].value).split("\n")[0]] = None
    return tuple(gaps or said), ends


def _later(
    reached: Iterable[ast.AST], journeys: dict[str, str], where: str
) -> tuple[str, ...]:
    """Every ``later(...)`` the code reaches. Refused without the owner's
    decision: a literal topic of the list, its day and the paper it stands in."""
    said: dict[str, None] = {}
    for node in reached:
        for item in ast.walk(node):
            if not (isinstance(item, ast.Call) and _is(item.func, "later")):
                continue
            words = [a.value for a in item.args if isinstance(a, ast.Constant)]
            named = {
                k.arg: k.value.value
                for k in item.keywords
                if isinstance(k.value, ast.Constant)
            }
            decided, paper = named.get("decided"), named.get("paper")
            if (
                len(words) != 2
                or len(item.args) != 2
                or not all(isinstance(w, str) and w for w in words)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(decided or ""))
                or not str(paper or "").endswith(".md")
            ):
                raise JourneyError(
                    f'{where}: write later("fair use", "what", '
                    'decided="2026-12-27", paper="<paper>.md")'
                )
            topic, what = words
            listed = (
                topic == "journey"
                and paper == LATER_PAPER
                and set(journeys) <= LATER_JOURNEYS
            )
            if topic not in LATER_TOPICS and not listed:
                raise JourneyError(
                    f"{where}: no decision puts {topic!r} of "
                    f"{', '.join(sorted(journeys))} later: it is a gap"
                )
            said[f"{LATER}{topic}: {what} ({decided}, {paper})"] = None
    return tuple(said)


def _marks(node: ast.AST, where: str) -> Iterator[tuple[list[str], str]]:
    """Every ``mark.journey(...)`` written in ``node``: its ids, and "part",
    "also" or "" for what it claims of them."""
    for item in ast.walk(node):
        if not (
            isinstance(item, ast.Call)
            and isinstance(item.func, ast.Attribute)
            and item.func.attr == "journey"
            and _is(item.func.value, "mark")
        ):
            continue
        ids = [
            a.value
            for a in item.args
            if isinstance(a, ast.Constant) and isinstance(a.value, str)
        ]
        said = {
            k.arg: k.value.value
            for k in item.keywords
            if k.arg in ("part", "also")
            and isinstance(k.value, ast.Constant)
            and isinstance(k.value.value, bool)
        }
        claims = [key for key, value in said.items() if value]
        if (
            not ids
            or len(ids) != len(item.args)
            or len(said) != len(item.keywords)
            or len(claims) > 1
        ):
            raise JourneyError(
                f'{where}:{item.lineno}: write mark.journey("E5", part=True) or '
                "also=True: literal ids, one of the two"
            )
        yield ids, claims[0] if claims else ""


def _cases(function: ast.FunctionDef) -> Iterator[tuple[str, ast.Call]]:
    """The ``pytest.param`` calls with marks, by their first literal."""
    for decorator in function.decorator_list:
        for item in ast.walk(decorator):
            if (
                isinstance(item, ast.Call)
                and _is(item.func, "param")
                and any(k.arg == "marks" for k in item.keywords)
            ):
                yield _words(item.args[0]) if item.args else "", item


def _tied(marks: Iterable[tuple[list[str], str]]) -> dict[str, str]:
    """id -> "part" where any mark says so, "also" where every mark does."""
    held: dict[str, str] = {}
    for ids, claim in marks:
        for one in ids:
            before = held.get(one, claim)
            said = {before, claim}
            held[one] = "part" if "part" in said else "" if "" in said else "also"
    return held


def scenarios(root: Path) -> tuple[list[Scenario], list[str], _Code]:
    """Every scenario that has a mark, and what under ``tests/scenarios`` is
    tied to no journey (a file, or a test of a file that has marks)."""
    code = _Code(root)
    found: list[Scenario] = []
    loose: list[str] = []
    folder = root / SCENARIOS
    for path in sorted((root / "tests").rglob("*.py")):
        scenario_file = path.parent == folder and path.name.startswith("test_")
        if not scenario_file and "mark.journey" not in path.read_text("utf-8"):
            continue
        module = code.module(path)
        whole: list[tuple[list[str], str]] = []
        if "pytestmark" in module.names:
            whole = list(_marks(module.names["pytestmark"], module.path))
        untied: list[str] = []
        marked = False
        for node in module.tree.body:
            if not (
                isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
            ):
                continue
            name = f"{module.path}::{node.name}"
            cases = list(_cases(node))
            of_cases = {id(x) for _, call in cases for x in ast.walk(call)}
            own: list[tuple[list[str], str]] = []
            for decorator in node.decorator_list:
                said = list(_marks(decorator, module.path))
                # a mark inside a param belongs to its case only
                if not any(id(x) in of_cases for x in ast.walk(decorator)):
                    own += said
            tied = [(name, "", _tied([*whole, *own]))]
            tied += [
                (f"{name}[{case}]", case, _tied(_marks(call, module.path)))
                for case, call in cases
            ]
            any_tied = False
            for ident, case, journeys in tied:
                if not journeys:
                    continue
                any_tied = marked = True
                reached = list(code.reach(module, node, case))
                gaps, ends = _missing(reached)
                after = _later(reached, journeys, ident)
                found.append(
                    Scenario(
                        ident,
                        module.path,
                        {one: said == "part" for one, said in journeys.items()},
                        gaps,
                        ends,
                        after,
                        again=frozenset(k for k, v in journeys.items() if v == "also"),
                    )
                )
            if not any_tied:
                _, ends = _missing(code.reach(module, node))
                untied.append(name + (" (ends in Missing)" if ends else ""))
        if scenario_file:
            loose += untied if marked else [module.path]
    return found, loose, code


# ── The figures ─────────────────────────────────────────────────────────────


#: Everything a class depends on: the walks and their helpers, the product's
#: code and declarations (the packs among them), and the reader itself.
_READ_FROM = (
    ("tests", "**/*.py"),
    ("app", "**/*.py"),
    ("packages", "*/src/**/*.py"),
    ("packages", "*/src/**/*.toml"),
    ("scripts", "walk_*.py"),
)


def read_hash(root: Path) -> str:
    """Of what a reading was made of. A change to any of it and the reading is
    old: the journeys page then says "not judged"."""
    held = hashlib.sha256()
    for folder, pattern in _READ_FROM:
        for path in sorted((root / folder).glob(pattern)):
            held.update(f"{path.relative_to(root).as_posix()}\0".encode())
            held.update(path.read_bytes())
    inventory = root / INVENTORY
    if inventory.is_file():
        said = json.loads(inventory.read_text("utf-8"))
        about = {k: v.get("about") for k, v in said.items() if v.get("about")}
        held.update(json.dumps(about, sort_keys=True).encode())
    return held.hexdigest()[:16]


def reading(root: Path) -> dict[str, Any] | None:
    """What the walk reader found, or None: never read, or something it was
    read from changed."""
    path = root / HONESTY
    if not path.is_file():
        return None
    said = json.loads(path.read_text("utf-8"))
    return said["tests"] if said.get("walks") == read_hash(root) else None


def _walked(journey: Journey, read: dict[str, Any]) -> list[dict[str, Any]]:
    """What was read of each walk of a journey; an unread one is not judged."""
    unread = {"classes": ["not judged"], "typed_rights": True, "finding": False}
    return [read.get(s.id.partition("[")[0], unread) for s in journey.scenarios]


def honest(journey: Journey, read: dict[str, Any]) -> bool:
    return journey.state == WRITTEN and not any(
        BARS & set(one["classes"]) for one in _walked(journey, read)
    )


def hired_only(journey: Journey, read: dict[str, Any]) -> bool:
    return honest(journey, read) and not any(
        one["typed_rights"] for one in _walked(journey, read)
    )


def handed(journey: Journey, read: dict[str, Any]) -> bool:
    """Written, and shown with rights the walk handed out itself (or by someone
    the reader couldn't name): the steps are shown, not that a role can do them."""
    return journey.state == WRITTEN and any(
        one["typed_rights"] for one in _walked(journey, read)
    )


def parts_later(journey: Journey) -> list[str]:
    return list(dict.fromkeys(p for s in journey.scenarios for p in s.later))


def later(journey: Journey) -> bool:
    return journey.state == WRITTEN and bool(parts_later(journey))


def unstopped(journey: Journey, read: dict[str, Any]) -> bool:
    return (
        journey.state == WRITTEN
        and not journey.stops
        and not any(one["finding"] for one in _walked(journey, read))
    )


def fingerprint(root: Path, code: _Code, journey: Journey) -> str:
    """Of what a yes was said to: the title, the scenario files and every
    scenario helper they import."""
    waiting = [code.module(root / s.path) for s in journey.scenarios]
    held: dict[str, str] = {}
    while waiting:
        module = waiting.pop()
        if module.path in held:
            continue
        held[module.path] = module.text
        for where, _ in module.imported.values():
            if other := code.named(where):
                waiting.append(other)
    said = "\0".join((journey.title, *(f"{k}\0{held[k]}" for k in sorted(held))))
    return hashlib.sha256(said.encode()).hexdigest()[:12]


def executed(journey: Journey, run: dict[str, Any] | None) -> str:
    """``passed``, ``failed``, ``partly run`` or ``not run``."""
    if run is None or not journey.scenarios:
        return NOT_RUN

    def of(listed: Iterable[str], ident: str) -> bool:
        return any(one == ident or one.startswith(f"{ident}[") for one in listed)

    if any(of(run.get("failed", ()), s.id) for s in journey.scenarios):
        return "failed"
    ran = [of(run.get("passed", ()), s.id) for s in journey.scenarios]
    if all(ran):
        return "passed"
    return "partly run" if any(ran) else NOT_RUN


def unknown_names(root: Path) -> tuple[dict[str, list[str]], int | None]:
    """Scenario id to the names it reaches that aren't declared, as
    ``walk_names.py`` finds them now, and how many places it could not look at.
    A tree without the example application has nothing to look them up in
    (``None``). Refused where the check can't say."""
    if not (root / "app/example/main.py").is_file():
        return {}, None
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "names.json"
        ran = subprocess.run(
            [sys.executable, str(root / "scripts/walk_names.py"), "--out", str(out)],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if not out.is_file():
            said = (ran.stderr or ran.stdout)[-2000:]
            raise JourneyError(
                f"the walks' names could not be looked up "
                f"(exit {ran.returncode}): {said}"
            )
        said = json.loads(out.read_text("utf-8"))
        return said["findings"], said["not_looked"]


def gather(
    root: Path = ROOT,
    run: dict[str, Any] | None = None,
    names: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """``run``: a result file of this very commit, already checked, or
    ``None``. ``names``: what ``unknown_names`` found, where already asked."""
    listed = json.loads((root / INVENTORY).read_text("utf-8"))
    journeys = {
        ident: Journey(
            ident,
            said["title"],
            said.get("missing", ""),
            said.get("owner", ""),
            stops=tuple(said.get("stop", ())),
        )
        for ident, said in listed.items()
    }
    found, loose, code = scenarios(root)
    unread: int | None = None
    if names is None:
        names, unread = unknown_names(root)
    found = [replace(s, unknown=tuple(names.get(s.id, ()))) for s in found]
    for scenario in found:
        for ident, part in scenario.journeys.items():
            if ident not in journeys:
                raise JourneyError(f"{scenario.id}: no journey {ident!r}")
            journeys[ident].scenarios.append(scenario)
            journeys[ident].part |= part
    yeses = root / YESES
    said = json.loads(yeses.read_text("utf-8")) if yeses.is_file() else {}
    read = reading(root)
    accepted, refused = _accepted(root, code, journeys, said, read)
    return {
        "journeys": list(journeys.values()),
        "accepted": accepted,
        "refused": refused,
        "executed": {i: executed(j, run) for i, j in journeys.items()},
        "ran": run is not None,
        "loose": loose,
        "read": read,
        "unread_names": unread,
    }


def _accepted(
    root: Path,
    code: _Code,
    journeys: Mapping[str, Journey],
    said: Mapping[str, Any],
    read: dict[str, Any] | None,
) -> tuple[frozenset[str], dict[str, str]]:
    """(accepted, why a recorded yes is refused). Codex's yes counts when it
    answers the owner's whole list, the journey is honestly written and one
    clean, compared run of this very tree on a frozen base passed all its
    scenarios (``component_register.Bench``)."""
    from scripts import component_register, test_levels

    if not said.keys() & journeys.keys():
        return frozenset(), {}
    table = component_register.bench(root)
    accepted, refused = set(), {}
    for ident in said.keys() & journeys.keys():
        journey = journeys[ident]
        applications = {
            test_levels.configuration_of(s.path, root) for s in journey.scenarios
        }
        why, _ = table.judge(
            ident,
            said[ident],
            fingerprint(root, code, journey),
            "+".join(sorted(applications)),
            component_register.proves_journey(
                {s.id.split("[", 1)[0] for s in journey.scenarios}
            ),
            journey=True,
        )
        if not why and (read is None or not honest(journey, read)):
            why = "not honestly written, or not read"
        if why:
            refused[ident] = why
        else:
            accepted.add(ident)
    return frozenset(accepted), dict(sorted(refused.items()))


def figures(data: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """The five figures, each for ERP, Sub and ours apart."""
    groups = [
        [j for j in data["journeys"] if j.id.startswith(letter)] for _, letter in GROUPS
    ]

    def of(held: Any) -> list[str]:
        return [f"{sum(1 for j in rows if held(j))} of {len(rows)}" for rows in groups]

    def run(rows: list[Journey]) -> str:
        if not data["ran"]:
            return NOT_RUN
        said = [data["executed"][j.id] for j in rows]
        return f"{said.count('passed')} passed, {said.count('failed')} failed"

    read = data["read"]

    def judged(held: Any) -> list[str]:
        if read is None:
            return ["not judged"] * len(groups)
        return of(lambda j: held(j, read))

    return [
        ("No scenario", of(lambda j: j.state == NONE)),
        ("Incomplete", of(lambda j: j.state == INCOMPLETE)),
        ("Written", of(lambda j: j.state == WRITTEN)),
        ("Honestly written", judged(honest)),
        ("Honestly written, with hired roles only", judged(hired_only)),
        ("Written, with rights handed out by the walk", judged(handed)),
        ("Written, with a part later by decision", of(later)),
        ("Written, without a known stop", judged(unstopped)),
        ("Executed", [run(rows) for rows in groups]),
        ("Accepted", of(lambda j: j.id in data["accepted"])),
    ]


def _cell(words: Iterable[str]) -> str:
    return "<br>".join(w.replace("|", "\\|").replace("\n", " ") for w in words) or "-"


def _missing_of(journey: Journey) -> list[str]:
    owner = journey.recorded_owner or "no owner named"
    if not journey.scenarios:
        return [f"[{owner}] {journey.recorded_missing or 'no scenario is written'}"]
    # a walk that marks one journey whole and another only in part names the
    # gaps of the whole one
    said = dict.fromkeys(
        g
        for s in journey.scenarios
        if not s.journeys[journey.id] or all(s.journeys.values())
        for g in s.gaps
    )
    if all(journey.id in s.again for s in journey.scenarios):
        said[f"[{owner}] only walked again: no walk claims the whole of it"] = None
    if journey.part:
        short = journey.recorded_missing or "a mark says it covers only part"
        said[f"[{owner}] {short}"] = None
    if not said and journey.state == INCOMPLETE:
        said["a scenario ends in Missing without naming what"] = None
    said.update(
        dict.fromkeys(f"[walks] {n}" for s in journey.scenarios for n in s.unknown)
    )
    said.update(dict.fromkeys(parts_later(journey)))
    said.update(dict.fromkeys(f"[known stop] {s}" for s in journey.stops))
    return list(said)


def _handed_names(data: dict[str, Any]) -> str:
    if data["read"] is None:
        return "Not judged: there is no current reading."
    named = [j.id for j in data["journeys"] if handed(j, data["read"])]
    return ", ".join(named) if named else "None."


def _unread_names(data: dict[str, Any]) -> list[str]:
    count = data.get("unread_names")
    if count is None:
        return []
    return [
        f"Names not looked at, being known only to a run: {count} places; "
        "`python scripts/walk_names.py --unread` names them.",
        "",
    ]


def _accepted_cell(data: dict[str, Any], ident: str) -> str:
    if ident in data["accepted"]:
        return "yes"
    why = data["refused"].get(ident)
    return _cell([f"no: {why}"]) if why else "no"


def render_page(data: dict[str, Any]) -> str:
    out = [
        "# Business journeys",
        "",
        "Generated by `scripts/module_catalog.py --journeys`. Don't edit.",
        "",
        "Written: every part is played to its end. Incomplete: a scenario ends "
        "in `Missing` or names a gap, a mark says it covers only part, or a "
        "scenario reaches a name the application doesn't declare "
        "(`scripts/walk_names.py`): it stops there, or gives a right nobody "
        "can hold. "
        "Honestly written: the walk reader (`scripts/walk_presses.py`) finds "
        "no protection replaced, no step beside the page and nothing it "
        "couldn't judge. Without a known stop: no reader finding and no stop "
        "recorded; only a run proves a walk. "
        "Executed counts only from a result file of this very commit. For a "
        "journey with no scenario, what is missing is what the inventory "
        "recorded, not read from code.",
        "",
        *_unread_names(data),
        "## Figures",
        "",
        "| Figure | " + " | ".join(name for name, _ in GROUPS) + " |",
        "|" + "---|" * (len(GROUPS) + 1),
        *(f"| {name} | " + " | ".join(said) + " |" for name, said in figures(data)),
        "",
        "## Written, with rights handed out by the walk",
        "",
        "The business steps are shown, not that a real role can do them.",
        "",
        _handed_names(data),
        "",
        "## Written, with a part later by decision",
        "",
        *(
            [
                f"- {j.id} {j.title}: {_cell(parts_later(j))}"
                for j in data["journeys"]
                if later(j)
            ]
            or ["None."]
        ),
        "",
        "## Journeys",
        "",
        "| Id | Journey | State | Executed | Accepted | Scenarios "
        "| What is missing, and whose |",
        "|---|---|---|---|---|---|---|",
    ]
    for j in data["journeys"]:
        out.append(
            f"| {j.id} | {_cell([j.title])} | {j.state} | {data['executed'][j.id]} "
            f"| {_accepted_cell(data, j.id)} "
            f"| {_cell(f'`{s.id}`' for s in j.scenarios)} "
            f"| {_cell(_missing_of(j))} |"
        )
    out += ["", "## Not tied to a journey", ""]
    out += [f"- `{name}`" for name in data["loose"]] or ["None."]
    return "\n".join(out) + "\n"
