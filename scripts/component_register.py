#!/usr/bin/env python3
# script-kind: developer-check
"""The component register: what was proved on which content, and what still
holds. Standard library only.

    python3 scripts/component_register.py begin JOB --out DIR [--postgresql V] \\
        [--prepared NAME=OUTCOME ...] -- GIVEN...
    python3 scripts/component_register.py end JOB --out DIR --exit CODE
    python3 scripts/component_register.py steps JOB --out DIR --outcome OUTCOME ...
    python3 scripts/component_register.py evidence --results DIR --out DIR \\
        --level LEVEL --gate CODE
    python3 scripts/component_register.py verify FILE --results DIR
    python3 scripts/module_catalog.py --components     # docs/COMPONENTS.md

Strict: what can't be shown to be safe doesn't count, and the page says why.

- **A run is what it declared** (``test_levels.declared``). Each job hands in one
  record: which run, attempt, commit and tree it is, how its database was
  prepared, what pytest was given, every case it was going to run, listed
  BEFORE the run, how pytest ended, and the digest of every report. One missing
  or cut off, or no verdict of the gate: the evidence says "incomplete" and
  proves nothing.
- **A case is a whole id**: file, class, function and parameters. What was listed
  is compared with what ran; what was skipped, left out, did not run or was not
  listed is named and is not proven.
- **One run proves it.** Nothing is put together from two runs or two attempts. A
  red case stands against every green run of the same content until it is solved.
- **Equal content is the whole tree equal**, but for `NOT_CONTENT`. A component
  whose own fingerprint still fits another run is shown as "would be reusable"
  and not counted.
- **A yes stands on what it names** (`Bench`): the owner's whole case list, a
  report that is there, the application, a run that was compared with GitHub's own
  files (``verify``) and, for a journey, Codex.
- **Nothing here holds a value.** The repository is public: a case is named by its
  code, its parameters are a digest, and a refusal says a fixed word.

A hosted run is made on a public snapshot whose commit is never ours, so its
content is what is compared, never its commit.

What a case is (component, relationship, composition, journey, the tree itself,
or not told by reading) is read from the file. Reading is all it is: a case can
reach more than its file and helpers name.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import platform
import re
import subprocess  # nosec B404 - git and pytest, no shell
import sys
import xml.etree.ElementTree as ET  # nosec B405 - our own reports
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from functools import cache, cached_property
from importlib import metadata
from pathlib import Path
from typing import Any, Final

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts import test_levels  # noqa: E402

ci_shard = test_levels.ci_shard

PAGE: Final = "docs/COMPONENTS.md"
YESES: Final = "docs/components_accepted.json"
EVIDENCE: Final = "docs/evidence"
#: The entries of YESES that are no component: the base is frozen; a red run of
#: this content was judged; a run was compared with the original files (its
#: checksum, kept by hand); a case file may replace what it proves, and why.
BASE: Final = "base"
SOLVED: Final = "solved"
VERIFIED: Final = "verified"
REPLACEMENTS: Final = "replacements"
#: Why a case may replace its own component or the kernel.
REASONS: Final = ("controlled clock", "planted fault")
#: The owner's own list: subject to its application and all its acceptance cases.
OWNER_LIST: Final = "docs/acceptance_cases.json"
BASE_CHANGED: Final = "the frozen base changed"
#: The one refusal of a yes that was whole and has been overtaken.
CHANGED: Final = "what it was said to changed"
FORMAT: Final = 2
KERNEL: Final = "kernel"
#: The whole list of what is no part of the content of a tree: the pages the
#: registers write, the evidence and the recorded yeses, the papers the public
#: snapshot leaves out, and every change log. All else counts, tests included.
NOT_CONTENT: Final = (
    PAGE,
    EVIDENCE,
    YESES,
    OWNER_LIST,
    "docs/RELATIONSHIPS.md",
    "docs/relationships_accepted.json",
    "docs/JOURNEYS.md",
    "docs/journeys_accepted.json",
    "docs/inventories/composability",
    "docs/ERP_SUB_PRODUCT_ROADMAP.md",
)
CHANGE_LOG: Final = "CHANGELOG.md"
JOURNEY, RELATIONSHIP, COMPOSITION = "journey", "relationship", "composition"
COMPONENT, TREE, UNTOLD = "component", "tree", "untold"
PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"
COUNTS: Final = (PASSED, FAILED, SKIPPED, "not_run")
OF_RELATIONSHIP: Final = "tests/test_every_kind.py::test_every_relationship"


class Refused(ValueError):
    """Why nothing of this counts. Said in public: fixed words, never a value."""


# -- the tree -----------------------------------------------------------------


def _git(repo: Path, *words: str) -> str:
    done = subprocess.run(  # nosec B603 B607 - fixed program
        ["git", "-C", str(repo), *words],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )
    if done.returncode:
        raise Refused(f"git {words[0]} failed")
    return done.stdout


def is_content(path: str) -> bool:
    return path.rsplit("/", 1)[-1] != CHANGE_LOG and not any(
        path == one or path.startswith(f"{one}/") for one in NOT_CONTENT
    )


def changed(repo: Path) -> list[str]:
    """What keeps the tree from being one commit's."""
    said = _git(repo, "status", "--porcelain", "--untracked-files=all")
    return [line[3:] for line in said.splitlines() if is_content(line[3:])]


def _content(repo: Path) -> dict[str, str]:
    """Path to git's mode and content id, of HEAD."""
    held = {}
    for entry in _git(repo, "ls-tree", "-r", "-z", "--full-tree", "HEAD").split("\0"):
        if entry:
            said, path = entry.split("\t", 1)
            mode, _, ident = said.split()
            held[path] = f"{mode} {ident}"
    return held


def digest(pairs: Iterable[tuple[str, str]]) -> str:
    said = "".join(f"{a}\0{b}\n" for a, b in sorted(pairs))
    return hashlib.sha256(said.encode()).hexdigest()[:16]


def _under(content: Mapping[str, str], *roots: str) -> list[tuple[str, str]]:
    return [
        (path, ident)
        for path, ident in content.items()
        if any(path == r or path.startswith(f"{r}/") for r in roots)
    ]


# -- components ---------------------------------------------------------------


def code_of(package: str) -> str:
    return package.removeprefix("dotmac-").replace("-", "_")


def part_of(name: str) -> str | None:
    """Which part of the package as shipped a file is; ``None``: not shipped."""
    held = name.split("/")
    base = held[-1]
    if held[0] == "tests" or name in ("CHANGELOG.md", "EXTRACTION.toml"):
        return None
    if base.lower().startswith("readme"):
        return None
    if "migrations" in held:
        return "database steps"
    if name == "pyproject.toml":
        return "dependencies"
    if "templates" in held or "static" in held:
        return "templates"
    if "setting" in base:
        return "setting defaults"
    if base in ("manifest.py", "record_kinds.py") or "links" in held:
        return "declarations"
    return "code"


@dataclass(frozen=True)
class Package:
    code: str
    folder: str
    version: str
    modules: tuple[str, ...]
    requires: tuple[str, ...]


def _dependencies(said: Mapping[str, Any]) -> list[str]:
    """What must be installed: an optional one is a relationship, not a base."""
    held = []
    poetry = said.get("tool", {}).get("poetry", {}).get("dependencies", {})
    for name, value in poetry.items():
        if not (isinstance(value, dict) and value.get("optional")):
            held.append(name)
    for line in said.get("project", {}).get("dependencies", ()):
        if found := re.match(r"[A-Za-z0-9_.-]+", line):
            held.append(found[0])
    return [n for n in held if n.startswith("dotmac-")]


def packages(repo: Path, content: Mapping[str, str]) -> dict[str, Package]:
    """Every folder under packages/, with all it requires, however far."""
    import tomllib

    direct: dict[str, list[str]] = {}
    found: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for folder in sorted({p.split("/")[1] for p in content if p.count("/") > 1
                          and p.startswith("packages/")}):  # fmt: skip
        project = repo / "packages" / folder / "pyproject.toml"
        said = tomllib.loads(project.read_text("utf-8")) if project.is_file() else {}
        version = said.get("tool", {}).get("poetry", {}).get("version") or said.get(
            "project", {}
        ).get("version", "")
        source = f"packages/{folder}/src/"
        modules = tuple(
            sorted(
                {
                    p.removeprefix(source).split("/")[0].removesuffix(".py")
                    for p in content
                    if p.startswith(source)
                }
            )
        )
        code = code_of(folder)
        direct[code] = [code_of(n) for n in _dependencies(said)]
        found[code] = (folder, str(version), modules)
    out = {}
    for code, (folder, version, modules) in found.items():
        seen: set[str] = set()
        waiting = list(direct[code])
        while waiting:
            one = waiting.pop()
            if one in direct and one != code and one not in seen:
                seen.add(one)
                waiting += direct[one]
        out[code] = Package(code, folder, version, modules, tuple(sorted(seen)))
    return out


def _asked(repo: Path, name: str, pattern: str) -> str:
    path = repo / name
    said = (
        set(re.findall(pattern, path.read_text("utf-8"))) if path.is_file() else set()
    )
    return ",".join(sorted(said))


def _test_kit(repo: Path, content: Mapping[str, str]) -> str:
    """What every case leans on: all under tests/ that is no case file, the
    root's conftest, the test database and pytest's own settings. The kit in
    the kernel's package is part of the kernel."""
    held = [
        (p, i)
        for p, i in _under(content, "tests", "conftest.py", "docker-compose.test.yml")
        if not p.rsplit("/", 1)[-1].startswith("test_") or p.endswith(".yml")
    ]
    project = repo / "pyproject.toml"
    if project.is_file():
        block = re.search(
            r"^\[tool\.pytest\.ini_options\]\n(.*?)(?=^\[|\Z)",
            project.read_text("utf-8"),
            re.M | re.S,
        )
        held.append(("pytest settings", block[1] if block else ""))
    return digest(held)


def prints(repo: Path = REPO) -> dict[str, Any]:
    """The fingerprints of HEAD: the whole content, the base, each component."""
    content = _content(repo)
    held = packages(repo, content)
    components: dict[str, dict[str, Any]] = {}
    for code, package in held.items():
        root = f"packages/{package.folder}/"
        parts: dict[str, list[tuple[str, str]]] = {}
        for path, ident in content.items():
            if path.startswith(root) and (part := part_of(path.removeprefix(root))):
                parts.setdefault(part, []).append((path.removeprefix(root), ident))
        components[code] = {
            "print": digest(x for said in parts.values() for x in said),
            "parts": {part: digest(said) for part, said in sorted(parts.items())},
            "requires": list(package.requires),
            "version": package.version,
        }
    contracts = [c for c in held if c.endswith("contracts")]
    base = {
        KERNEL: components.get(KERNEL, {}).get("print", ""),
        "contracts": digest((c, components[c]["print"]) for c in contracts),
        "test kit": _test_kit(repo, content),
        "lock file": content.get("poetry.lock", ""),
        "python asked": _asked(
            repo,
            ".github/workflows/test-levels.yml",
            r'python-version: "([0-9.]+)"',
        ),
        "postgresql asked": _asked(
            repo, "docker-compose.test.yml", r"image:\s*postgres:([0-9.]+)"
        ),
    }
    return {
        "whole": digest((p, i) for p, i in content.items() if is_content(p)),
        "base": base,
        "components": components,
    }


def base_print(mine: Mapping[str, Any]) -> str:
    return digest(mine["base"].items())


def base_of(mine: Mapping[str, Any], code: str) -> dict[str, str]:
    """The base of one component: the shared one and what it requires."""
    components = mine["components"]
    held = dict(mine["base"])
    for required in components.get(code, {}).get("requires", ()):
        if required != KERNEL and required in components:
            held[f"required {required}"] = components[required]["print"]
    return held


# -- the cases ----------------------------------------------------------------


@dataclass(frozen=True)
class CaseFile:
    path: str
    #: What its cases prove, but for its journeys.
    layer: str
    #: Every case the file writes, ``Class::function`` or ``function``.
    cases: frozenset[str]
    journeys: frozenset[str]
    #: The component of its component cases.
    component: str
    #: The application it starts and whether it needs a database.
    configuration: str
    #: What it replaces of its component, of what that needs, or of the kernel:
    #: then none of its cases counts, but for a listed reason.
    replaces: frozenset[str]

    def layer_of(self, case: str) -> str:
        """``case``: ``Class::function``, with or without its parameters."""
        return JOURNEY if case.split("[", 1)[0] in self.journeys else self.layer


_DOTTED = re.compile(r"(dotmac_[a-z0-9_]+)(\.\w+)*(:\w+)?")


def _reached(repo: Path, name: str) -> list[str]:
    seen: list[str] = []
    waiting = [name]
    while waiting:
        file = waiting.pop()
        if file not in seen:
            seen.append(file)
            waiting += test_levels._imported_tests(repo, file)
    return seen


#: The recorder as it is called or imported, not the English word.
_RECORDER = re.compile(
    r"record_result|recorded\(|import[^\n]*\brecorded\b|^\s+recorded,$", re.M
)


@cache
def _text(repo: Path, file: str) -> str:
    return (repo / file).read_text("utf-8")


@cache
def _records(repo: Path, name: str) -> bool:
    """`ci_shard.records_cases`, asked only where the recorder is written."""
    return any(
        _RECORDER.search(_text(repo, file)) for file in _reached(repo, name)
    ) and ci_shard.records_cases(name, repo)


@cache
def _named(repo: Path, file: str) -> frozenset[str]:
    """Module roots ``dotmac_x`` this one file imports, or names as a whole
    text (a patch, a process of its own)."""
    if "dotmac_" not in _text(repo, file):
        return frozenset()
    said = (*test_levels._imports(repo, file), *test_levels._texts(repo, file))
    return frozenset(
        found[1] for word in said if (found := _DOTTED.fullmatch(word)) is not None
    )


@cache
def _replaced(repo: Path, file: str) -> frozenset[str]:
    """Module roots this file replaces something of: ``setattr``, ``delattr``,
    ``patch`` and ``sys.modules``."""
    if "dotmac_" not in _text(repo, file):
        return frozenset()
    tree = test_levels._tree(repo, file)
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                bound[a.asname or a.name.split(".")[0]] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                bound[a.asname or a.name] = f"{node.module}.{a.name}"

    def of(node: ast.expr) -> str:
        if isinstance(node, ast.Constant):
            return str(node.value).split(".")[0]
        while isinstance(node, ast.Attribute | ast.Subscript | ast.Call):
            node = node.func if isinstance(node, ast.Call) else node.value
        return bound.get(getattr(node, "id", ""), "").split(".")[0]

    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute):
                    found.add(of(target))
                elif isinstance(target, ast.Subscript) and ast.unparse(
                    target.value
                ).endswith("sys.modules"):
                    found.add(of(target.slice))
            continue
        if not isinstance(node, ast.Call) or not node.args:
            continue
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name not in ("setattr", "delattr", "setitem", "dict", "patch", "object"):
            continue
        said = ast.unparse(node.func)
        last = said.rsplit(".", 1)[-1]
        if last in ("setitem", "dict") and ast.unparse(node.args[0]) == "sys.modules":
            keys = node.args[1].keys if isinstance(node.args[1], ast.Dict) else []
            found.update(of(k) for k in (keys or node.args[1:2]) if k is not None)
        elif (last in ("setattr", "delattr") and "." in said) or re.search(
            r"(^|\.)patch(\.object)?$", said
        ):
            found.add(of(node.args[0]))
    return frozenset(f for f in found if f.startswith("dotmac_"))


def _written(tree: ast.Module) -> dict[str, bool]:
    """Every case a file writes, by class and function; whether it is a journey."""

    def marked(node: ast.AST) -> bool:
        return any(
            isinstance(x, ast.Attribute)
            and x.attr == "journey"
            and ast.unparse(x.value).endswith("mark")
            for x in ast.walk(node)
        )

    out: dict[str, bool] = {}

    def read(body: list[ast.stmt], inside: str, journey: bool) -> None:
        whole = journey or any(
            isinstance(n, ast.Assign)
            and any(getattr(t, "id", "") == "pytestmark" for t in n.targets)
            and marked(n)
            for n in body
        )
        for node in body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                own = whole or any(marked(d) for d in node.decorator_list)
                read(node.body, f"{inside}{node.name}::", own)
            elif isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef
            ) and node.name.startswith("test_"):
                out[inside + node.name] = whole or any(
                    marked(d) for d in node.decorator_list
                )

    read(tree.body, "", False)
    return out


def read_cases(
    repo: Path, components: Mapping[str, Mapping[str, Any]]
) -> dict[str, CaseFile]:
    """Every test file of the tree that holds a case. ``components``: of
    `prints`."""
    modules = {
        module: package.code
        for package in packages(repo, _content(repo)).values()
        for module in package.modules
    }
    modules.setdefault("dotmac_commit_mark", KERNEL)
    out = {}
    for name in ci_shard.all_test_files(repo):
        written = _written(test_levels._tree(repo, name))
        if not written:
            continue
        touches = frozenset(
            modules[root]
            for file in _reached(repo, name)
            for root in _named(repo, file)
            if root in modules
        )
        application = test_levels.configuration_of(name, repo)
        others = touches - {KERNEL}
        owners = [
            c for c in others if others - {c} <= set(components[c].get("requires", ()))
        ]
        component = ""
        if _records(repo, name):
            layer = RELATIONSHIP
        elif name.rsplit("/", 1)[1].startswith("test_composition"):
            layer = COMPOSITION
        elif len(owners) == 1:
            layer, component = COMPONENT, owners[0]
        elif not others and application == "bare":
            layer = COMPONENT if touches else TREE
            component = KERNEL if touches else ""
        else:
            layer = UNTOLD
        proves = {
            component,
            KERNEL,
            *components.get(component, {}).get("requires", ()),
        }
        replaced = frozenset(
            modules[root]
            for file in (name, *test_levels._helpers(repo, name))
            for root in _replaced(repo, file)
            if root in modules
        )
        database = "|database" if test_levels.needs_database(name, repo) else ""
        out[name] = CaseFile(
            path=name,
            layer=layer,
            cases=frozenset(written),
            journeys=frozenset(c for c, journey in written.items() if journey),
            component=component,
            configuration=application + database,
            replaces=replaced & proves,
        )
    return out


def case_prints(repo: Path, cases: Mapping[str, CaseFile]) -> dict[str, str]:
    """Per component: of the files its component cases stand in."""
    content = _content(repo)
    held: dict[str, list[tuple[str, str]]] = {}
    for name, file in cases.items():
        if file.layer == COMPONENT:
            held.setdefault(file.component, []).append((name, content.get(name, "")))
    return {code: digest(said) for code, said in held.items()}


# -- relationships ------------------------------------------------------------


def relationship_modules(ident: str) -> frozenset[str]:
    """The modules an id ``type:module.kind.column>target`` names."""
    said = ident.split(":", 1)[-1]
    return frozenset(end.split(".", 1)[0] for end in said.split(">") if end)


# -- what a job hands in ------------------------------------------------------


@dataclass(frozen=True)
class Identity:
    """The one run everything of an evidence file is of."""

    #: GitHub's id and attempt. A second attempt is another run.
    run: str
    commit: str
    tree: str


def identity(repo: Path, run: str, commit: str) -> Identity:
    """Of a tree without changes that is at ``commit``."""
    if not re.fullmatch(r"\d+-\d+", run):
        raise Refused("a run is its id and attempt")
    if _git(repo, "rev-parse", "HEAD").strip() != commit:
        raise Refused("the tree is at another commit")
    if changed(repo):
        raise Refused("changed tree")
    return Identity(run, commit, _git(repo, "rev-parse", "HEAD^{tree}").strip())


@dataclass(frozen=True)
class JobRecord:
    """``job-<name>.json``, beside the reports of the job."""

    job: str
    run: str
    commit: str
    tree: str
    given: list[str]
    #: What had to be done to its database first, and how each ended.
    prepared: dict[str, str]
    python: str
    postgresql: str
    #: Every installed package and its version, by a job that runs cases.
    installed: dict[str, str]
    #: How the listing of its cases ended, and the cases (`ci_shard.safe_case`).
    collected: int
    expected: list[str]
    #: Of `finish`: how pytest ended, what was listed and did not run, and the
    #: digest of every report. Without them the job was cut off.
    exit: str = ""
    missing: list[str] = field(default_factory=list)
    reports: dict[str, str] = field(default_factory=dict)

    @property
    def files(self) -> list[str]:
        return sorted(
            {w.split("::", 1)[0] for w in self.given if not w.startswith("--")}
        )


def _record_at(folder: Path, job: str) -> Path:
    return folder / f"job-{job}.json"


def read_record(path: Path) -> JobRecord:
    """A job's record, checked, or `Refused`."""
    try:
        said = json.loads(path.read_text("utf-8"))
    except ValueError:
        raise Refused("a job's record is cut off") from None
    if not isinstance(said, dict) or set(said) != set(JobRecord.__annotations__):
        raise Refused("a job's record of another form")
    for name, value in said.items():
        wanted: type = {
            "collected": int,
            **dict.fromkeys(("given", "expected", "missing"), list),
            **dict.fromkeys(("prepared", "installed", "reports"), dict),
        }.get(name, str)
        inside = (
            [*value, *value.values()]
            if isinstance(value, dict)
            else value
            if isinstance(value, list)
            else []
        )
        if not isinstance(value, wanted) or not all(isinstance(x, str) for x in inside):
            raise Refused("a job's record of another form")
    return JobRecord(**said)


def list_cases(given: Sequence[str], repo: Path = REPO) -> tuple[int, list[str]]:
    """(how the listing ended, every case pytest would run), by pytest itself in
    a process of its own; each package apart, as it is run. No case runs."""
    groups: dict[str, list[str]] = {}
    for word in given:
        package = word.split("/")[1] if word.startswith("packages/") else ""
        groups.setdefault(package, []).append(word)
    ended, found = 0, []
    for words in groups.values():
        done = subprocess.run(  # nosec B603 - fixed program
            [
                *(sys.executable, "-m", "pytest", "-o", "addopts=", "--collect-only"),
                *("-q", "--disable-warnings", "-p", "no:cacheprovider", *words),
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        ended = ended or done.returncode
        found += [
            ci_shard.safe_case(line.strip())
            for line in done.stdout.splitlines()
            if ci_shard.NODE_RE.match(line.strip())
        ]
    return ended, sorted(found)


def _installed() -> dict[str, str]:
    held = {
        str(d.metadata["Name"]).lower(): d.version for d in metadata.distributions()
    }
    return dict(sorted(held.items()))


def begin(
    job: str,
    folder: Path,
    who: Identity,
    given: Sequence[str],
    listed: tuple[int, list[str]],
    *,
    prepared: Mapping[str, str],
    postgresql: str,
) -> JobRecord:
    """Written before the first case. ``listed``: of `list_cases`."""
    record = JobRecord(
        job=job,
        run=who.run,
        commit=who.commit,
        tree=who.tree,
        given=list(given),
        prepared=dict(prepared),
        python=platform.python_version(),
        postgresql=postgresql.strip(),
        installed=_installed() if given else {},
        collected=listed[0],
        expected=listed[1],
    )
    folder.mkdir(parents=True, exist_ok=True)
    _record_at(folder, job).write_text(json.dumps(asdict(record), indent=1), "utf-8")
    return record


def _digest_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _reports(folder: Path) -> tuple[list[Path], list[Path]]:
    """(junit reports, files of relationship results), of one job's folder."""
    return sorted(folder.glob("*junit*.xml")), sorted(folder.glob("case-results*.json"))


def finish(job: str, folder: Path, who: Identity, code: str) -> JobRecord:
    """Written after pytest ended, in the same job: every report gets this run's
    identity by its digest. A report of another run or commit is refused."""
    record = read_record(_record_at(folder, job))
    if (record.run, record.commit, record.tree) != (who.run, who.commit, who.tree):
        raise Refused("the record is of another run or content")
    junit, results = _reports(folder)
    for path in results:
        said = json.loads(path.read_text("utf-8"))
        if (said.get("run"), said.get("commit")) != (who.run, who.commit):
            raise Refused("relationship results of another run or commit")
    ran: set[str] = set()
    for path in junit:
        ran |= set(_outcomes(path, record.files)[0])
    record = JobRecord(
        **{
            **asdict(record),
            "exit": code,
            "missing": _compared(set(record.expected), ran)[0],
            "reports": {path.name: _digest_of(path) for path in [*junit, *results]},
        }
    )
    _record_at(folder, job).write_text(json.dumps(asdict(record), indent=1), "utf-8")
    return record


# -- what the reports say -----------------------------------------------------


@cache
def _parsed(path: Path, _digest: str) -> ET.Element:
    return ET.parse(path).getroot()  # noqa: S314  # nosec B314 - our own reports


def _case_id(case: ET.Element, modules: Mapping[str, str]) -> str | None:
    """The whole id of a reported case: file, class, function and parameters."""
    words = case.get("classname", "").split(".")
    for end in range(len(words), 0, -1):
        if path := modules.get(".".join(words[:end])):
            return ci_shard.safe_case(
                "::".join((path, *words[end:], case.get("name", "")))
            )
    return None


def _how(case: ET.Element) -> str:
    if case.find("failure") is not None or case.find("error") is not None:
        return FAILED
    return SKIPPED if case.find("skipped") is not None else PASSED


def _outcomes(
    report: Path, files: Iterable[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """(case to outcome, the same for what is a case of none of ``files``: a file
    that did not import is one). A failure stays, whatever is said beside it."""
    modules = {name.removesuffix(".py").replace("/", "."): name for name in files}
    out: dict[str, str] = {}
    strangers: dict[str, str] = {}
    worse = (FAILED, SKIPPED, PASSED)
    for case in _parsed(report, _digest_of(report)).iter("testcase"):
        ident = _case_id(case, modules)
        held = strangers if ident is None else out
        ident = ident or ci_shard.safe_case(
            f"[{case.get('classname')}.{case.get('name')}"
        )
        held[ident] = min(_how(case), held.get(ident, PASSED), key=worse.index)
    return out, strangers


def _left_out(report: Path) -> list[str]:
    """What the project's own configuration kept out, as the commit mark says."""
    return [
        ci_shard.safe_case(said.get("value", "").rsplit(" [-m ", 1)[0])
        for said in _parsed(report, _digest_of(report)).iter("property")
        if said.get("name") in ("left_out", "folder_not_run")
    ]


def _compared(expected: set[str], ran: set[str]) -> tuple[list[str], list[str]]:
    """(listed and not run, run and not listed). The few functions whose id
    changes with every listing are compared by their number."""
    missing, extra = sorted(expected - ran), sorted(ran - expected)
    for function in ci_shard.DRIFTING_IDS:
        gone = [i for i in missing if i.split("[", 1)[0] == function]
        new = [i for i in extra if i.split("[", 1)[0] == function]
        if len(gone) == len(new):
            missing = [i for i in missing if i not in gone]
            extra = [i for i in extra if i not in new]
    return missing, extra


# -- what a run writes --------------------------------------------------------


def _checksum(said: Mapping[str, Any]) -> str:
    body = {k: v for k, v in said.items() if k != "checksum"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _unfit(job: test_levels.Job, record: JobRecord, folder: Path, who: Identity) -> str:
    """Why what this job handed in is not its whole part of the run."""
    if (record.run, record.commit, record.tree) != (who.run, who.commit, who.tree):
        return "of another run or content"
    if not record.exit:
        return "cut off"
    if record.exit not in test_levels.FINISHED:
        return "it did not end by itself"
    if tuple(record.given) != job.given:
        return "it ran another list"
    if job.given and (record.collected or not record.expected):
        return "its cases could not be listed"
    if job.database and (
        record.prepared.get("database") != "success" or not record.postgresql
    ):
        return "its database was not prepared"
    if set(record.prepared.values()) - {"success", "skipped"}:
        return "a step before it failed"
    junit, results = _reports(folder)
    there = {p.name: p for p in [*junit, *results]}
    if job.given and not any(name.endswith(".xml") for name in record.reports):
        return "it has no report"
    for name, said in record.reports.items():
        if name not in there or _digest_of(there[name]) != said:
            return "a report is missing or is another"
    marked = [there[n] for n in record.reports if n.endswith(".xml")]
    if test_levels._unmarked(marked, who.commit):
        return "a report without the commit mark"
    return ""


def _handed(
    results: Path,
) -> tuple[dict[str, tuple[JobRecord, Path]], list[str]]:
    """(job to its record and folder, what is wrong)."""
    found: dict[str, tuple[JobRecord, Path]] = {}
    problems = []
    for path in sorted(results.rglob("job-*.json")):
        try:
            record = read_record(path)
        except Refused as why:
            problems.append(str(why))
            continue
        if record.job in found:
            problems.append("two records of one job")
        found[record.job] = (record, path.parent)
    return found, problems


def _red(results: Path, files: Iterable[str]) -> tuple[list[str], list[str]]:
    """(every failed case of every report there is, handed in or not; what is
    wrong). A failure is kept whatever the rest of the run is worth."""
    red: set[str] = set()
    problems = []
    names = list(files)
    for report in sorted(results.rglob("*junit*.xml")):
        try:
            for said in _outcomes(report, names):
                red |= {ident for ident, how in said.items() if how == FAILED}
        except ET.ParseError:
            problems.append("a report can't be read")
    return sorted(red), problems


def _proofs(
    folders: Iterable[tuple[JobRecord, Path]], outcomes: Mapping[str, str]
) -> dict[str, str]:
    """Relationship (its digest) to the properties proved of it: every recorded
    case of the property passed, and so did the relationship's own test."""
    held: dict[str, dict[str, set[str]]] = {}
    for record, folder in folders:
        for name in record.reports:
            if not name.endswith(".json"):
                continue
            for one in json.loads((folder / name).read_text("utf-8"))["results"]:
                of = held.setdefault(relationship_key(one["id"]), {})
                of.setdefault(str(one["property"]), set()).add(one["outcome"])
    return {
        key: " ".join(proven)
        for key, said in sorted(held.items())
        if outcomes.get(f"{OF_RELATIONSHIP}[#{key}]") == PASSED
        and not any(FAILED in how for how in said.values())
        and (
            proven := sorted(
                p
                for p, how in said.items()
                if how == {PASSED} and re.fullmatch(r"G\d+", p)
            )
        )
    }


def relationship_key(ident: str) -> str:
    """As the parameter of its test is written: no more than a digest."""
    return ci_shard.safe_case(f"x[{ident}]")[3:-1]


def _rows(
    cases: Mapping[str, CaseFile], listed: set[str], outcomes: Mapping[str, str]
) -> dict[str, dict[str, dict[str, dict[str, int]]]]:
    """Component, configuration and case file to the counts of its cases."""
    of_file: dict[str, list[str]] = {}
    for ident in listed:
        of_file.setdefault(ident.split("::", 1)[0], []).append(ident)
    rows: dict[str, dict[str, dict[str, dict[str, int]]]] = {}
    for path, file in sorted(cases.items()):
        if file.layer != COMPONENT:
            continue
        row = dict.fromkeys(COUNTS, 0)
        rows.setdefault(file.component, {}).setdefault(file.configuration, {})[path] = (
            row
        )
        here = [
            i
            for i in of_file.get(path, ())
            if file.layer_of(i.split("::", 1)[1]) == COMPONENT
        ]
        named = {i.split("[", 1)[0] for i in here}
        row["not_run"] += sum(
            f"{path}::{case}" not in named for case in file.cases - file.journeys
        )
        for ident in here:
            row[outcomes.get(ident, "not_run")] += 1
    return rows


def evidence(
    results: Path, who: Identity, level: str, gate: str, repo: Path = REPO
) -> dict[str, Any]:
    """The small file of one run, made where it ran. ``gate``: how the gate of
    the run ended. It is written of every run; one that is not complete keeps
    what failed, and proves nothing."""
    if who != identity(repo, who.run, who.commit):
        raise Refused("the tree is of another run or content")
    plan = test_levels.declared(level, repo)
    mine = prints(repo)
    cases = read_cases(repo, mine["components"])
    for code, printed in case_prints(repo, cases).items():
        mine["components"].setdefault(code, {})["cases"] = printed
    records, problems = _handed(results)
    red, unread = _red(results, ci_shard.all_test_files(repo))
    problems += unread
    if gate not in test_levels.FINISHED:
        problems.append("the gate gave no verdict")
    outcomes: dict[str, str] = {}
    unproven: dict[str, str] = {}
    listed: set[str] = set()
    good: list[tuple[JobRecord, Path]] = []
    for job in plan:
        if job.name not in records:
            problems.append(f"{job.name}: it handed nothing in")
            continue
        record, folder = records.pop(job.name)
        if why := _unfit(job, record, folder, who):
            problems.append(f"{job.name}: {why}")
            continue
        good.append((record, folder))
        expected = set(record.expected)
        if expected & listed:
            problems.append(f"{job.name}: another job listed the same case")
        listed |= expected
        ran: dict[str, str] = {}
        for name in record.reports:
            if name.endswith(".xml"):
                placed, strangers = _outcomes(folder / name, job.files)
                ran |= placed
                if strangers:
                    problems.append(f"{job.name}: a report names cases it can't place")
                unproven |= dict.fromkeys(_left_out(folder / name), "left out")
        missing, extra = _compared(expected, set(ran))
        unproven |= dict.fromkeys(missing, "did not run")
        unproven |= dict.fromkeys(extra, "was not listed")
        unproven |= {i: SKIPPED for i, how in ran.items() if how == SKIPPED}
        named = {ident.split("[", 1)[0] for ident in expected}
        for path in job.files:
            only = job.only.get(path)
            for case in cases[path].cases if path in cases else ():
                if only is None or case.rsplit("::", 1)[-1] in only:
                    if f"{path}::{case}" not in named:
                        unproven[f"{path}::{case}"] = "was not listed"
        outcomes |= {i: how for i, how in ran.items() if i not in extra}
        if record.exit != "0" and FAILED not in ran.values():
            red.append(f"{job.name}: it ended with {record.exit}")
    if records:
        problems.append("a job the run did not declare handed something in")
    versions = {}
    for name in ("python", "postgresql"):
        held = sorted({v for r, _ in good if (v := str(getattr(r, name)))})
        if len(held) > 1:
            problems.append(f"two versions of {name}")
        versions[name] = held[0] if held else ""
    installed = [r.installed for r, _ in good if r.given]
    if any(one != installed[0] for one in installed):
        problems.append("two sets of installed packages")
    complete = not problems
    said: dict[str, Any] = {
        "format": FORMAT,
        "run": who.run,
        "commit": who.commit,
        "tree": who.tree,
        "level": level,
        "gate": gate,
        **versions,
        "installed": installed[0] if installed else {},
        # Application to its modules, what is switched off and the names of the
        # settings that differ. No job records it yet, so no yes on an
        # application counts (`Bench`): written by whoever builds the recorder.
        "configurations": {},
        "complete": complete,
        "problems": sorted(set(problems)),
        "red": red,
        "unproven": dict(sorted(unproven.items())),
        "cases_ran": len(outcomes),
        "jobs": {
            r.job: {"exit": r.exit, "cases": len(r.expected), "reports": r.reports}
            for r, _ in good
        },
        "prints": mine,
        "components": _rows(cases, listed, outcomes) if complete else {},
        "replaces": {p: sorted(c.replaces) for p, c in cases.items() if c.replaces},
        "journeys": {
            ident: how
            for ident, how in sorted(outcomes.items())
            if (file := cases.get(ident.split("::", 1)[0]))
            and file.layer_of(ident.split("::", 1)[1]) == JOURNEY
        }
        if complete
        else {},
        "relationships": _proofs(good, outcomes) if complete else {},
    }
    said["checksum"] = _checksum(said)
    return said


def verify(path: Path, results: Path, repo: Path = REPO) -> list[str]:
    """An evidence file against the raw reports: made again from them, in a
    checkout of the very snapshot the run had. What differs."""
    said = read(path)
    who = identity(repo, said["run"], said["commit"])
    again = evidence(results, who, said["level"], said["gate"], repo)
    return [
        f"{key}: the reports say another" for key in again if again[key] != said[key]
    ]


# -- reading ------------------------------------------------------------------

_SHAPE: Final = {
    "format": int,
    "complete": bool,
    "cases_ran": int,
    **dict.fromkeys(("problems", "red"), list),
    **dict.fromkeys(
        ("run", "commit", "tree", "level", "gate", "python", "postgresql", "checksum"),
        str,
    ),
    **dict.fromkeys(
        (
            *("unproven", "jobs", "prints", "components", "journeys"),
            *("relationships", "replaces", "installed", "configurations"),
        ),
        dict,
    ),
}


def read(path: Path) -> dict[str, Any]:
    """An evidence file, checked, or `Refused`."""
    try:
        said = json.loads(path.read_text("utf-8"))
    except ValueError:
        raise Refused("empty or cut off") from None
    if not isinstance(said, dict) or any(
        not isinstance(said.get(k), t) for k, t in _SHAPE.items()
    ):
        raise Refused("not an evidence file")
    if said["format"] != FORMAT:
        raise Refused("of another form")
    if said["checksum"] != _checksum(said):
        raise Refused("its checksum does not fit what it says")
    if path.stem != said["run"] or not re.fullmatch(r"\d+-\d+", said["run"]):
        raise Refused("it is of another run than its name says")
    return said


def _order(said: Mapping[str, Any]) -> tuple[int, ...]:
    return tuple(map(int, str(said["run"]).split("-")))


def kept(repo: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """(the evidence files, newest first; what was refused and why)."""
    good, refused = [], []
    for path in sorted((repo / EVIDENCE).glob("*.json")):
        try:
            good.append(read(path))
        except Refused as why:
            refused.append(f"{path.name}: {why}")
    return sorted(good, key=_order, reverse=True), refused


def verdict_of(said: Mapping[str, Any]) -> str:
    """``clean``, or the first thing that keeps the run from proving anything:
    not complete, a failure, a case that is not proven, a gate that refused."""

    def first(names: Sequence[str]) -> str:
        more = f" and {len(names) - 1} more" if len(names) > 1 else ""
        return f"{names[0]}{more}"

    if said["red"]:
        return f"red: {first(said['red'])}"
    if not said["complete"]:
        return f"incomplete: {first(said['problems'])}"
    if said["unproven"]:
        return "not proven: " + first([f"{i} {w}" for i, w in said["unproven"].items()])
    if said["gate"] != "0" or not said["cases_ran"]:
        return "its gate refused it"
    return "clean"


def unfit_versions(said: Mapping[str, Any], mine: Mapping[str, Any]) -> list[str]:
    """The one difference allowed is the patch level, and the page shows it."""
    out = []
    for name, parts in (("python", 2), ("postgresql", 1)):
        ran = ".".join(re.findall(r"\d+", said[name])[:parts])
        wanted = mine["base"][f"{name} asked"]
        if ran != ".".join(wanted.split(".")[:parts]):
            out.append(f"{name} {said[name] or 'not said'} ran, {wanted} asked")
    return out


@dataclass(frozen=True)
class Proof:
    """What the kept runs prove of the tree as it is."""

    #: The clean runs of this very content, newest first. Each stands alone.
    runs: tuple[dict[str, Any], ...]
    #: Every complete run of this content, clean or not.
    same: tuple[dict[str, Any], ...]
    #: Why no run counts; empty where one does.
    why: str


def proof(
    repo: Path, mine: Mapping[str, Any], held: Iterable[dict[str, Any]] | None = None
) -> Proof:
    if changed(repo):
        return Proof((), (), "changed tree")
    if held is None:
        held = kept(repo)[0]
    here = [s for s in held if s["prints"]["whole"] == mine["whole"]]
    same = tuple(s for s in here if s["complete"])
    solved = _entries(yeses(repo), SOLVED)
    since: tuple[int, ...] = ()
    for said in here:
        if not said["red"]:
            continue
        if _signed(solved.get(said["run"])).get("checksum") != said["checksum"]:
            return Proof((), same, f"run {said['run']} is {verdict_of(said)}, unsolved")
        since = max(since, _order(said))
    # a judged failure needs a green run after it, never one from before
    runs = tuple(
        s
        for s in same
        if verdict_of(s) == "clean"
        and not unfit_versions(s, mine)
        and _order(s) > since
    )
    if runs:
        return Proof(runs, same, "")
    if not here:
        return Proof((), (), "no run of this content")
    left = [*unfit_versions(here[0], mine), "no green run after a red one"]
    why = verdict_of(here[0])
    return Proof(
        (), same, f"run {here[0]['run']}: {left[0] if why == 'clean' else why}"
    )


def lapse_causes(
    said: Mapping[str, Any], mine: Mapping[str, Any], code: str
) -> list[str]:
    """What changed for a component since a run; empty: its own fingerprint, its
    base and its cases still fit, which is not yet proof (`Proof`)."""
    theirs = said["prints"]
    was = theirs["components"].get(code)
    now = mine["components"].get(code, {})
    if was is None:
        return ["the component was not there"]
    out = []
    if was.get("print") != now.get("print"):
        parts = sorted(
            p
            for p in {*was.get("parts", {}), *now.get("parts", {})}
            if was.get("parts", {}).get(p) != now.get("parts", {}).get(p)
        )
        out.append(f"content: {', '.join(parts)}")
    before, after = base_of(theirs, code), base_of(mine, code)
    if moved := sorted(k for k in {*before, *after} if before.get(k) != after.get(k)):
        out.append(f"base: {', '.join(moved)}")
    if was.get("cases", "") != now.get("cases", ""):
        out.append("its cases changed")
    return out + unfit_versions(said, mine)


# -- acceptance ---------------------------------------------------------------


def yeses(repo: Path, name: str = YESES) -> dict[str, Any]:
    path = repo / name
    return json.loads(path.read_text("utf-8")) if path.is_file() else {}


def _entries(said: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    held = said.get(name)
    return held if isinstance(held, Mapping) else {}


def _signed(entry: object, *also: str) -> Mapping[str, Any]:
    """The entry where it has all it needs, else nothing."""
    needed = ("by", "on", "why", *also)
    whole = isinstance(entry, Mapping) and all(entry.get(k) for k in needed)
    return entry if isinstance(entry, Mapping) and whole else {}


def case_list(owner: Mapping[str, Any]) -> str:
    """What a yes says of the owner's list: its application and every case."""
    return digest([("application", str(owner.get("application")))]
                  + [("case", str(c)) for c in owner.get("cases", ())])  # fmt: skip


@dataclass(frozen=True)
class Bench:
    """All that a yes is held against, read once for a tree."""

    repo: Path
    #: The fingerprints of the tree; ``None``: worked out when first asked for.
    prints: dict[str, Any] | None
    held: tuple[dict[str, Any], ...]
    refused: tuple[str, ...]
    said: dict[str, Any]
    owner: dict[str, Any]

    @cached_property
    def mine(self) -> dict[str, Any]:
        return prints(self.repo) if self.prints is None else self.prints

    @cached_property
    def found(self) -> Proof:
        return proof(self.repo, self.mine, self.held)

    @cached_property
    def not_frozen(self) -> str:
        """Empty where the base is frozen as it is now; else why it is not."""
        if self.said.get(BASE) is None:
            return "not frozen"
        if not (entry := _signed(self.said[BASE], "contract")):
            return "the freeze lacks by, on, why or contract"
        return "" if entry["contract"] == base_print(self.mine) else BASE_CHANGED

    def verified(self, run: Mapping[str, Any]) -> bool:
        """Compared with the original files by a person, who kept its digest."""
        entry = _entries(self.said, VERIFIED).get(run["run"])
        return (
            isinstance(entry, Mapping)
            and bool(entry.get("by") and entry.get("on"))
            and entry.get("checksum") == run["checksum"]
        )

    def replaced(self, run: Mapping[str, Any], path: str) -> bool:
        """Whether a case file replaces what it proves without a listed reason,
        given to the file as it is now (``file``, its sha256). The real way must be
        proved in the same run by a file that replaces nothing (``real``)."""
        if path not in run["replaces"]:
            return False
        listed = _entries(self.said, REPLACEMENTS).get(path)
        entry = _signed(listed, "real", "file")
        if entry.get("why") not in REASONS:
            return True
        now = self.repo / path
        if not now.is_file() or _digest_of(now) != entry["file"]:
            return True
        real = entry["real"]
        ran = [
            files[real]
            for held in run["components"].values()
            for files in held.values()
            if real in files
        ]
        return real in run["replaces"] or not any(map(_whole, ran))

    def counts(
        self, run: Mapping[str, Any], code: str, configuration: str
    ) -> Counter[str]:
        """Of a component's cases in a run, without the files that replace."""
        files = run["components"].get(code, {}).get(configuration, {})
        out: Counter[str] = Counter(dict.fromkeys((*COUNTS, "stand_in"), 0))
        for path, row in files.items():
            if self.replaced(run, path):
                out["stand_in"] += sum(row.values())
            else:
                out.update(row)
        return out

    def judge(
        self,
        subject: str,
        entry: Any,
        contract: str,
        application: str,
        proves: Callable[[Mapping[str, Any]], bool],
        *,
        journey: bool = False,
    ) -> tuple[str, bool]:
        """(why a recorded yes does not count, empty where it does; whether it
        once did). ``proves``: whether one run has all of the subject. Fixed
        words: the reason stands on a public page."""
        run = {s["run"]: s for s in self.held}
        judged = run.get(str(entry.get("run"))) if isinstance(entry, Mapping) else None
        why = self._unsigned(subject, entry, application, journey)
        if why:
            return why, False
        if (
            judged is None
            or not self.verified(judged)
            or verdict_of(judged) != "clean"
            or not proves(judged)
        ):
            why = "the run it names is not kept, not compared with the original "
            return why + "files, or does not prove it", False
        if application != "bare" and not judged["configurations"].get(application):
            return "what its application had installed and set is not recorded", False
        if entry["contract"] != contract:
            return CHANGED, True
        if self.not_frozen:
            return f"base: {self.not_frozen}", True
        now = [r for r in self.found.runs if self.verified(r) and proves(r)]
        if not now:
            return self.found.why or "no compared run of this tree proves it", True
        # the judgement stays where its contract does; its proof is made again,
        # and on another base by the whole run
        same_base = [r for r in now if base_print(r["prints"]) ==
                     base_print(judged["prints"]) or r["level"] == "all"]  # fmt: skip
        return "" if same_base else "the base changed: it needs a full run", True

    def _unsigned(
        self, subject: str, entry: Any, application: str, journey: bool
    ) -> str:
        """Why the entry itself is no yes to the whole of the owner's list."""
        if not isinstance(entry, Mapping):
            return "not an entry"
        needed = ("by", "on", "contract", "report", "report_digest", "run")
        if missing := [k for k in needed if not entry.get(k)]:
            return f"lacks {', '.join(missing)}"
        if journey and entry["by"] != "Codex":
            return "only Codex accepts a journey"
        if entry["by"] == "Codex" and not entry.get("model"):
            return "Codex is named with its model"
        owner = _entries(self.owner, subject)
        if not owner.get("cases"):
            return "the owner's list has no case of it"
        if entry.get("case_list") != case_list(owner):
            return "said to another case list than the owner's"
        if owner.get("application") != application:
            return "the owner's list names another application"
        answers = _entries(entry, "cases")
        whole = {str(case): "accepted" for case in owner["cases"]}
        if dict(answers) != whole:
            good = sum(answers.get(case) == "accepted" for case in whole)
            return f"{good} of the owner's {len(whole)} cases are accepted"
        path = (self.repo / str(entry["report"])).resolve()
        if not path.is_relative_to((self.repo / EVIDENCE).resolve()):
            return f"its report is not kept in {EVIDENCE}"
        if not path.is_file() or _digest_of(path) != entry["report_digest"]:
            return "its report is not there, or is another"
        return ""


def _whole(row: Mapping[str, int]) -> bool:
    return bool(row[PASSED]) and not any(row[k] for k in COUNTS if k != PASSED)


def bench(repo: Path = REPO, mine: dict[str, Any] | None = None) -> Bench:
    held, refused = kept(repo)
    return Bench(
        repo,
        mine,
        tuple(held),
        tuple(refused),
        yeses(repo),
        yeses(repo, OWNER_LIST),
    )


def proves_journey(functions: set[str]) -> Callable[[Mapping[str, Any]], bool]:
    """A clean run passed every case it listed, so a function that is in it
    passed with all its parameters."""
    return lambda run: (
        bool(functions) and functions <= {i.split("[", 1)[0] for i in run["journeys"]}
    )


def proves_relationship(
    ident: str, properties: set[str]
) -> Callable[[Mapping[str, Any]], bool]:
    key = relationship_key(ident)
    return lambda run: (
        bool(properties)
        and properties <= set(run["relationships"].get(key, "").split())
    )


def promises(repo: Path, code: str) -> str:
    """Of what a component says it can do: its records, actions and links."""
    path = repo / "docs" / "completeness.json"
    said = json.loads(path.read_text("utf-8")) if path.is_file() else {}
    held = [
        (kind, name)
        for kind in ("actions", "records")
        for name in said.get(kind, {})
        if name.split(".", 1)[0] == code
    ] + [
        ("links", name)
        for name in said.get("links", {})
        if code in relationship_modules(name)
    ]
    return digest(held)


def yes_print(repo: Path, mine: Mapping[str, Any], code: str) -> str:
    """What a component's yes is said to: its promises and its own cases."""
    cases = mine["components"].get(code, {}).get("cases", "")
    return digest((("promises", promises(repo, code)), ("cases", cases)))


# -- the page -----------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    component: str
    configuration: str
    written: int
    #: "written", "executed", "accepted", "lapsed" or "no case".
    state: str
    result: str
    why: str


def _judge(
    code: str,
    configuration: str,
    written: int,
    table: Bench,
    contract: str,
) -> Row:
    def proves(said: Mapping[str, Any]) -> bool:
        return _whole(table.counts(said, code, configuration))

    notes = []
    result = ""
    counts = [
        (s, c)
        for s in table.found.same
        if (c := table.counts(s, code, configuration))[PASSED]
        + c[FAILED]
        + c["stand_in"]
    ]
    if counts:
        said, row = counts[0]
        result = (
            f"run {said['run']}: {row[PASSED]} passed, {row[FAILED]} failed, "
            f"{row[SKIPPED]} skipped, {row['not_run']} not run"
        )
        if row["stand_in"]:
            result += f", {row['stand_in']} of files that replace what they prove"
    earlier = [
        s
        for s in table.held
        if s["prints"]["whole"] != table.mine["whole"]
        and verdict_of(s) == "clean"
        and proves(s)
    ]
    if earlier and not any(map(proves, table.found.runs)):
        causes = lapse_causes(earlier[0], table.mine, code)
        notes.append(
            f"earlier evidence no longer fits (run {earlier[0]['run']}: "
            f"{'; '.join(causes)})"
            if causes
            else f"would be reusable from run {earlier[0]['run']}, its own content "
            "being equal; not counted, for the rest of the tree changed"
        )
    state = "executed" if counts else "written"
    subject = f"{code}@{configuration}"
    if (entry := table.said.get(subject)) is not None:
        application = configuration.removesuffix("|database")
        why, once = table.judge(subject, entry, contract, application, proves)
        if why:
            state = "lapsed" if once else state
            notes.append(f"a yes is not counted: {why}")
        else:
            state = "accepted"
            notes.append(f"accepted by {entry['by']} on {entry['on']}")
    return Row(code, configuration, written, state, result, "; ".join(notes))


def used_by(repo: Path, held: Mapping[str, Package]) -> dict[str, list[str]]:
    """Component to the applications whose files import it, directly or through
    another: the folders of app/ with an assembly, and ``app``, the reference."""
    modules = {m: p.code for p in held.values() for m in p.modules}
    folders = sorted(
        p.name for p in (repo / "app").glob("*") if (p / "assembly.py").is_file()
    )
    files = {name: sorted((repo / "app" / name).rglob("*.py")) for name in folders}
    reference = sorted((repo / "app").glob("*.py"))
    reference += sorted((repo / "app" / "features").rglob("*.py"))
    if reference:
        files["app"] = reference
    said: dict[str, set[str]] = {}
    takes: dict[str, set[str]] = {}
    for application, paths in files.items():
        said[application], takes[application] = set(), set()
        for path in paths:
            for word in test_levels._imports(repo, path.relative_to(repo).as_posix()):
                root = word.split(".")
                if root[0] in modules:
                    said[application].add(modules[root[0]])
                elif root[0] == "app" and len(root) > 1:
                    other = root[1] if root[1] in folders else "app"
                    if other in files:
                        takes[application].add(other)
    for _ in files:
        for application in files:
            for other in takes[application]:
                said[application] |= said[other]
    out: dict[str, list[str]] = {}
    for application, codes in said.items():
        for code in codes:
            out.setdefault(code, []).append(application)
    return {code: sorted(names) for code, names in out.items()}


def gather(repo: Path = REPO) -> dict[str, Any]:
    mine = prints(repo)
    cases = read_cases(repo, mine["components"])
    for code, printed in case_prints(repo, cases).items():
        mine["components"].setdefault(code, {})["cases"] = printed
    table = bench(repo, mine)
    said = table.said
    written: dict[tuple[str, str], int] = {}
    layers: dict[str, int] = {}
    files: dict[str, int] = {}
    for file in cases.values():
        of_cases = [file.layer_of(case) for case in file.cases]
        for layer in set(of_cases):
            files[layer] = files.get(layer, 0) + 1
        for layer in of_cases:
            layers[layer] = layers.get(layer, 0) + 1
            if layer == COMPONENT:
                key = (file.component, file.configuration)
                written[key] = written.get(key, 0) + 1
    rows = []
    for code in sorted(mine["components"]):
        configurations = sorted(c for k, c in written if k == code)
        if not configurations:
            rows.append(Row(code, "-", 0, "no case", "", ""))
        for configuration in configurations:
            rows.append(
                _judge(
                    code,
                    configuration,
                    written[code, configuration],
                    table,
                    yes_print(repo, mine, code),
                )
            )
    declared = repo / "docs" / "completeness.json"
    declarations = json.loads(declared.read_text("utf-8")) if declared.is_file() else {}
    return {
        "rows": rows,
        "prints": mine,
        "layers": layers,
        "files": files,
        "used": used_by(repo, packages(repo, _content(repo))),
        "declarations": declarations,
        "runs": table.held,
        "refused": table.refused,
        "not_frozen": table.not_frozen,
        "found": table.found,
        "unknown": sorted(
            set(said)
            - {BASE, SOLVED, VERIFIED, REPLACEMENTS}
            - {f"{r.component}@{r.configuration}" for r in rows}
        ),
    }


def _cell(words: str) -> str:
    return words.replace("|", "\\|").replace("\n", " ") or "-"


def render_page(data: Mapping[str, Any]) -> str:
    mine = data["prints"]
    not_frozen = data["not_frozen"]
    out = [
        "# Components",
        "",
        "Generated by `scripts/module_catalog.py --components`. Don't edit.",
        "",
        "Written: the case exists. Executed: it ran in a complete hosted run of "
        "this very tree, green or red. Accepted: one clean run of this tree, "
        "compared with the original files, holds every case of it, and a yes to "
        f"the owner's whole list (`{OWNER_LIST}`) is recorded in `{YESES}`. "
        "Lapsed: was accepted; with the cause.",
        "",
        "Clean: every declared job handed in its part, every listed case ran and "
        "passed, nothing was skipped or left out, and the gate agreed. A red run "
        "of this tree stands against every other run of it until it is solved "
        f"(`{SOLVED}` in the same file) and a later run is green. The whole tree "
        "must be equal, but for: "
        + ", ".join(f"`{name}`" for name in NOT_CONTENT)
        + f" and each `{CHANGE_LOG}`. A component whose own content is equal is "
        'named "would be reusable" and isn\'t counted until its isolation is '
        "proved.",
        "",
        "## Base",
        "",
        (
            f"**Diagnosis**: every run is diagnosis, base {not_frozen}."
            if not_frozen
            else "Frozen as it is now."
        ),
        "",
        f"The base now is `{base_print(mine)}`. It is frozen by this entry of "
        f'`{YESES}`: `"base": {{"by": "...", "on": "<day>", "why": "...", '
        f'"contract": "{base_print(mine)}"}}`.',
        "",
        "## Runs",
        "",
        "| Run | Level | Python | PostgreSQL | Of this tree | Verdict | Cases |",
        "|---|---|---|---|---|---|---|",
        *(
            f"| {s['run']} | {_cell(s['level'])}{' (diagnosis)' if not_frozen else ''} "
            f"| {_cell(s['python'])} | {_cell(s['postgresql'])} "
            f"| {'yes' if s['prints']['whole'] == mine['whole'] else 'no'} "
            f"| {_cell(verdict_of(s))} | {s['cases_ran']} |"
            for s in data["runs"]
        ),
    ]
    if not data["runs"]:
        out.append("| none | - | - | - | - | - | - |")
    if data["found"].why:
        out += ["", f"**Nothing counts**: {data['found'].why}."]
    for line in data["refused"]:
        out += ["", f"Refused: {line}"]
    if data["unknown"]:
        out += [
            "",
            "A yes is recorded for what is not here and counts for nothing: "
            + ", ".join(data["unknown"]),
        ]
    layers = data["layers"]
    out += [
        "",
        "## Cases by what they prove, read from the files",
        "",
        "| Counted | Component | Relationship | Composition | Journey "
        "| The tree itself | Not told by reading |",
        "|---|---|---|---|---|---|---|",
        *(
            f"| {name} | "
            + " | ".join(
                str(held.get(k, 0))
                for k in (COMPONENT, RELATIONSHIP, COMPOSITION, JOURNEY, TREE, UNTOLD)
            )
            + " |"
            for name, held in (("cases", layers), ("files", data["files"]))
        ),
        "",
        "Not told: the file names several components, or starts an application "
        "and names none. They count for no component.",
        "",
        "## Components",
        "",
        "`kernel` is the kernel's own cases. A configuration is the application "
        "the case starts (`bare`: none) and whether it needs a database. "
        "Declared: records, actions and relationships "
        "(`docs/RELATIONSHIPS.md`).",
        "",
        "| Component | Version | Fingerprint | Declared | Used by | Configuration "
        "| Written | State | Evidence | Why |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    declared = data["declarations"]
    for row in data["rows"]:
        component = mine["components"][row.component]
        counts = [
            sum(
                1 for n in declared.get(kind, {}) if n.split(".", 1)[0] == row.component
            )
            for kind in ("records", "actions")
        ]
        counts.append(
            sum(
                1
                for n in declared.get("links", {})
                if row.component in relationship_modules(n)
            )
        )
        out.append(
            f"| {row.component} | {component['version']} | {component['print']} "
            f"| {' / '.join(map(str, counts))} "
            f"| {_cell(', '.join(data['used'].get(row.component, ())))} "
            f"| {_cell(row.configuration)} | {row.written} | {row.state} "
            f"| {_cell(row.result)} | {_cell(row.why)} |"
        )
    return "\n".join(out) + "\n"


# -- command line -------------------------------------------------------------


def _pairs(words: Sequence[str]) -> dict[str, str]:
    return {name: how for name, _, how in (w.partition("=") for w in words)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="the component register")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("begin", "end", "steps"):
        command = sub.add_parser(name)
        command.add_argument("job")
        command.add_argument("--out", type=Path, required=True)
        if name == "end":
            command.add_argument("--exit", required=True)
            continue
        command.add_argument("--postgresql", default="")
        command.add_argument("--prepared", action="append", default=[])
        if name == "steps":
            command.add_argument("--outcome", required=True)
        else:
            command.add_argument("given", nargs="+")
    command = sub.add_parser("evidence")
    command.add_argument("--results", type=Path, required=True)
    command.add_argument("--out", type=Path, required=True)
    command.add_argument("--level", required=True)
    command.add_argument("--gate", required=True)
    command = sub.add_parser("verify")
    command.add_argument("file", type=Path)
    command.add_argument("--results", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "verify":
            problems = verify(args.file, args.results, REPO)
            for problem in problems:
                print(problem, file=sys.stderr)
            if not problems:
                kept_now = read(args.file)
                print(f"{kept_now['run']}: made again from its reports; keep apart "
                      f"its checksum {kept_now['checksum']}")  # fmt: skip
            return 1 if problems else 0
        run = "-".join(
            os.environ.get(f"GITHUB_RUN_{word}", "") for word in ("ID", "ATTEMPT")
        )
        who = identity(REPO, run, os.environ.get("GITHUB_SHA", ""))
        if args.cmd == "begin":
            record = begin(
                args.job,
                args.out,
                who,
                args.given,
                list_cases(args.given, REPO),
                prepared=_pairs(args.prepared),
                postgresql=args.postgresql,
            )
            print(f"{args.job}: {len(record.expected)} cases listed")
        elif args.cmd == "end":
            finish(args.job, args.out, who, args.exit)
        elif args.cmd == "steps":
            begin(
                args.job,
                args.out,
                who,
                (),
                (0, []),
                prepared=_pairs(args.prepared),
                postgresql=args.postgresql,
            )
            finish(args.job, args.out, who, "0" if args.outcome == "success" else "1")
        else:
            said = evidence(args.results, who, args.level, args.gate, REPO)
            args.out.mkdir(parents=True, exist_ok=True)
            out = args.out / f"{run}.json"
            out.write_text(json.dumps(said, indent=1, sort_keys=True), "utf-8")
            _tell(f"Evidence of run {run}: {verdict_of(said)}")
    except Refused as why:
        _tell(f"Nothing counts: {why}")
        return 2
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as fault:
        # what it says may hold a value: only its kind is told
        _tell(f"Nothing counts: {type(fault).__name__}")
        return 2
    return 0


def _tell(line: str) -> None:
    """In the log, and on the run's public page."""
    print(line, file=sys.stderr)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"- {line}\n")


if __name__ == "__main__":
    sys.exit(main())
