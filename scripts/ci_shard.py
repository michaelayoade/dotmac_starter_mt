#!/usr/bin/env python3
"""Deterministic test-file sharding for the CI `unit` and `integration` lanes.

Stdlib only; no pytest plugin, no new dependency.

The split is a PARTITION OF TEST FILES, computed from the tree:

* ``files``  prints the files of one shard. Every discovered file is assigned to
  exactly one shard (greedy longest-processing-time over the recorded weights),
  so a file cannot be dropped or run twice by construction. A file with no
  recorded weight gets ``DEFAULT_WEIGHT`` and is still assigned.
* ``verify`` proves disjoint + complete for a lane at a shard count.
* ``gate``   is the no-test-dropped proof run by the aggregate `unit` /
  `integration` jobs: the union of every shard's collected node ids must equal
  the node ids of one unsharded ``--collect-only`` over the original pytest
  target, with no node id in two shards, and every shard's junit must hold at
  least as many testcases as the node ids it collected. It also refuses a test
  file that ran no case and a skip without a reason (``judge_files``, which the
  test levels use too). A skip that starts ``run <folder>/run.sh`` declares
  equipment: reported NOT RUN.
* ``ran`` holds a job that runs files by name to the same judgement, where
  equipment is no excuse.
* ``coverage`` proves that every test file of the repository is in exactly one
  lane: ``unit``, ``integration``, ``packages``, or a path a step of ci.yml
  runs by name outside those two.
* ``run-packages`` is the ``packages`` lane: each package's own tests in their
  own process, refusing a skip unless the file needs equipment it brings a
  script for (printed as NOT RUN).
* ``case-shards`` prints the shards that must hand in relationship results.
* ``weights`` rewrites the recorded seconds from a run's junit files.
* ``merge-junit`` concatenates shard junit files so the existing evidence
  checks (which read one document) see the whole lane.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import subprocess  # nosec B404 - runs pytest, no shell
import sys
import xml.etree.ElementTree as ET
from functools import cache
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WEIGHTS = Path(__file__).resolve().parent / "ci_shard_weights.json"
DEFAULT_WEIGHT = 0.5

# pytest's default `norecursedirs`, so discovery here matches collection.
NORECURSE = (
    ".*",
    "build",
    "dist",
    "CVS",
    "_darcs",
    "{arch}",
    "*.egg",
    "venv",
    "node_modules",
)
PATTERNS = ("test_*.py", "*_test.py")

# The exact pytest targets the lanes ran before sharding.
LANES = {
    "unit": {
        "roots": ("tests/unit", "tests/architecture"),
        # needs `age`, which only its own job installs
        "exclude": ("tests/unit/test_foundation_backup_client_docker.py",),
    },
    "integration": {
        "roots": ("tests",),
        "exclude": (
            "tests/unit",
            "tests/architecture",
            "tests/compatibility/test_browser_document_policy.py",
            "tests/test_billing_opening_import_memory.py",
        ),
    },
}
#: A path ci.yml runs by name that neither `unit` nor `integration` takes.
NAMED_RE = re.compile(
    r"pytest\s+(packages/[\w-]+/tests(?:/[\w/.-]+)?"
    r"|tests/compatibility/test_browser_document_policy\.py"
    r"|tests/test_billing_opening_import_memory\.py"
    r"|tests/unit/test_foundation_backup_client_docker\.py)"
)
#: A whole file that needs equipment says which script brings it up.
EQUIPMENT_RE = re.compile(
    r"^pytestmark = pytest\.mark\.skipif\([^\n]*reason=\"run (\S+/run\.sh)\"\)",
    re.MULTILINE,
)
NODE_RE = re.compile(r"^(?:tests|packages)/[^\s:]+\.py::\S")


def discover(lane: str, repo: Path = REPO) -> list[str]:
    spec = LANES[lane]
    excluded = tuple(spec["exclude"])
    found: set[str] = set()
    for root in spec["roots"]:
        for path in (repo / root).rglob("*.py"):
            rel = path.relative_to(repo)
            if any(
                fnmatch.fnmatch(part, pat)
                for part in rel.parts[:-1]
                for pat in NORECURSE
            ):
                continue
            if not any(fnmatch.fnmatch(path.name, pat) for pat in PATTERNS):
                continue
            posix = rel.as_posix()
            if any(posix == e or posix.startswith(e + "/") for e in excluded):
                continue
            found.add(posix)
    return sorted(found)


def all_test_files(repo: Path = REPO) -> list[str]:
    """Every test file of the tree: a test name inside a `tests` folder."""
    found = []
    for folder, folders, names in os.walk(repo):
        folders[:] = [
            d for d in folders if not any(fnmatch.fnmatch(d, p) for p in NORECURSE)
        ]
        parts = Path(folder).relative_to(repo).parts
        if "tests" not in parts:
            continue
        found += [
            "/".join((*parts, name))
            for name in names
            if any(fnmatch.fnmatch(name, pattern) for pattern in PATTERNS)
        ]
    return sorted(found)


def named_paths(repo: Path = REPO) -> list[str]:
    """What ci.yml runs by name. A comment is not a run."""
    lines = (repo / ".github/workflows/ci.yml").read_text().splitlines()
    text = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    return sorted(set(NAMED_RE.findall(text)))


def lanes(repo: Path = REPO) -> dict[str, list[str]]:
    """Each lane of the full run and the files it takes."""
    files = all_test_files(repo)
    taken = {lane: discover(lane, repo) for lane in LANES}
    for path in named_paths(repo):
        taken[path] = [f for f in files if f == path or f.startswith(path + "/")]
    named = {f for path, held in taken.items() if path not in LANES for f in held}
    taken["packages"] = [
        f for f in files if f.startswith("packages/") and f not in named
    ]
    return taken


def coverage(repo: Path = REPO) -> list[str]:
    """Return problems: a test file no lane takes, or more than one."""
    files = all_test_files(repo)
    owners: dict[str, list[str]] = {f: [] for f in files}
    for lane, held in lanes(repo).items():
        for name in held:
            owners.setdefault(name, []).append(lane)
    problems = [
        f"{name}: in {len(held)} lanes {held}"
        for name, held in sorted(owners.items())
        if len(held) != 1
    ]
    return problems if files else ["no test files discovered"]


#: The calls of the test kit's recorder that write a relationship result.
RECORDER = ("recorded", "record_result")
_KIT = "dotmac_kernel.testing"
_DEFINED = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def _test_module(module: str, at: str, repo: Path) -> str | None:
    """The file under a `tests` folder that an import in ``at`` names."""
    path = module.replace(".", "/") + ".py"
    for candidate in (path, f"{Path(at).parent.as_posix()}/{path}"):
        if "tests" in candidate.split("/")[:-1] and (repo / candidate).is_file():
            return candidate
    return None


@cache
def _source(repo: Path, name: str) -> tuple[ast.Module, dict[str, tuple], dict]:
    """(tree, what each imported name leads to, the top-level definitions)."""
    tree = ast.parse((repo / name).read_text(encoding="utf-8"))
    bound: dict[str, tuple] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if found := _test_module(alias.name, name, repo):
                    bound[alias.asname or alias.name] = ("module", found)
        elif isinstance(node, ast.ImportFrom):
            said = node.module or ""
            if node.level:
                above = Path(name).parts[: -node.level]
                said = ".".join((*above, said)).rstrip(".")
            for alias in node.names:
                local = alias.asname or alias.name
                full = f"{said}.{alias.name}"
                if full == f"{_KIT}.case_results":
                    bound[local] = ("kit",)
                elif said == f"{_KIT}.case_results" and alias.name in RECORDER:
                    bound[local] = ("recorder",)
                elif found := _test_module(full, name, repo):
                    bound[local] = ("module", found)
                elif found := _test_module(said, name, repo):
                    bound[local] = ("name", found, alias.name)
    defined: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, _DEFINED):
            defined[node.name] = node
        elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            defined |= {t.id: node.value for t in targets if isinstance(t, ast.Name)}
    return tree, bound, defined


def _used(node: ast.AST) -> set[str]:
    """Every dotted name used in ``node``, and every argument name (a fixture
    is asked for by it). An import by itself uses nothing."""
    used: set[str] = set()
    for item in ast.walk(node):
        if isinstance(item, ast.arg):
            used.add(item.arg)
            continue
        parts: list[str] = []
        while isinstance(item, ast.Attribute):
            parts.append(item.attr)
            item = item.value
        if isinstance(item, ast.Name):
            used.add(".".join([item.id, *reversed(parts)]))
    return used


def _leads(repo: Path, file: str, node: ast.AST) -> tuple[bool, tuple]:
    """(``node`` of ``file`` calls the recorder itself, the (file, symbol)s of
    this file and of others that it uses)."""
    _, bound, defined = _source(repo, file)
    if any(said == ("kit",) for said in bound.values()) and any(
        isinstance(item, ast.Call) and getattr(item.func, "attr", "") in RECORDER
        for item in ast.walk(node)
    ):
        return True, ()
    uses: list[tuple[str, str]] = []
    for dotted in _used(node):
        parts = dotted.split(".")
        if bound.get(parts[0]) == ("recorder",):
            return True, ()
        if parts[0] in defined:
            uses.append((file, parts[0]))
            continue
        for cut in range(len(parts), 0, -1):
            said = bound.get(".".join(parts[:cut]))
            if said is None:
                continue
            if said[0] == "name":
                uses.append((said[1], said[2]))
            elif said[0] == "module" and cut < len(parts):
                uses.append((said[1], parts[cut]))
            break
    return False, tuple(uses)


@cache
def _symbol(repo: Path, file: str, symbol: str) -> tuple[bool, tuple]:
    """``_leads`` of what ``symbol`` of ``file`` is, defined or imported there."""
    _, bound, defined = _source(repo, file)
    if symbol in defined:
        return _leads(repo, file, defined[symbol])
    said = bound.get(symbol)
    return False, (((said[1], said[2]),) if said and said[0] == "name" else ())


def records_cases(name: str, repo: Path = REPO) -> bool:
    """Whether a test file writes relationship results: it calls the test kit's
    recorder, or uses something of a file under tests/ that does, however far.
    Importing such a file for something else is not recording."""
    tree, bound, _ = _source(repo, name)
    direct, waiting = _leads(repo, name, tree)
    # a test imported from another file is collected here, and records here
    waiting = list(waiting) + [
        (said[1], said[2])
        for said in bound.values()
        if said[0] == "name" and said[2].startswith("test_")
    ]
    seen: set[tuple[str, str]] = set()
    while not direct and waiting:
        used = waiting.pop()
        if used not in seen:
            seen.add(used)
            direct, more = _symbol(repo, *used)
            waiting += more
    return direct


def recording_shards(parts: list[list[str]], repo: Path = REPO) -> list[int]:
    """The shards (from 1) that must hand in a result file."""
    return [
        number
        for number, files in enumerate(parts, 1)
        if any(records_cases(name, repo) for name in files)
    ]


def equipment_script(name: str, repo: Path = REPO) -> str | None:
    """The script of the equipment a whole file needs, if it brings one."""
    said = EQUIPMENT_RE.search((repo / name).read_text(encoding="utf-8"))
    if not said:
        return None
    script = repo / Path(name).parent / said.group(1)
    return said.group(1) if script.is_file() else None


def _test_names(path: Path) -> set[str]:
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    names = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        inner = node.body if isinstance(node, ast.ClassDef) else [node]
        if isinstance(node, ast.ClassDef) and not node.name.startswith("Test"):
            continue
        names |= {
            n.name
            for n in inner
            if isinstance(n, functions) and n.name.startswith("test_")
        }
    return names


def judge_package(
    files: list[str], junit: Path, repo: Path = REPO
) -> tuple[list[str], list[str]]:
    """(problems, files not run for want of equipment) of one package's run."""
    if not junit.is_file():
        return [f"{junit.name}: no junit was written"], []
    cases = list(ET.parse(junit).iter("testcase"))  # noqa: S314 # nosec B314 - our own CI junit
    problems, not_run = [], []
    for name in files:
        module = name.removesuffix(".py").replace("/", ".")
        held = [
            c
            for c in cases
            if f"{c.get('classname', '')}.".startswith(module + ".")
            or c.get("name") == module
        ]
        skipped = [c.get("name", "") for c in held if c.find("skipped") is not None]
        script = equipment_script(name, repo)
        if script and len(skipped) == len(held):
            not_run.append(f"{name}: needs equipment ({script})")
            continue
        if skipped:
            problems.append(f"{name}: skipped, so not proved: {skipped[:3]}")
        seen = {c.get("name", "").split("[", 1)[0] for c in held}
        missing = sorted(_test_names(repo / name) - seen)
        if missing or not held:
            problems.append(f"{name}: tests that did not run: {missing[:3]}")
    return problems, not_run


#: A skip that declares equipment the run does not have: it starts with the
#: script, beside the file or below its folder, that brings it up.
NEEDS_RE = re.compile(r"run (\S+/run\.sh)(?=$|:)")
#: A skip that says the run lacked a database: a run here has to bring it.
NO_DATABASE_RE = re.compile(
    r"DATABASE_URL\S* (is )?not set|PostgreSQL( URL| with two logins)? required"
    r"|needs (a |real )?Postgres|requires TEST_\w*DATABASE_URL"
)


def tell_not_run(lines: list[str]) -> None:
    """Print what was not run, and put it in the job's summary."""
    for line in lines:
        print(f"NOT RUN {line}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and lines:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("".join(f"- NOT RUN {line}\n" for line in lines))


#: The applications that have no set yet: one literal, read without importing.
NOT_MADE = ("tests/composition_declared.py", "APPLICATIONS")


def not_made(repo: Path = REPO) -> list[str]:
    """One line for each application that isn't composed yet, for every gate's
    summary. The list is empty before anything is accepted."""
    name, wanted = NOT_MADE
    if not (repo / name).is_file():
        return []
    for node in ast.parse((repo / name).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == wanted:
            held = ast.literal_eval(node.value)
            return [
                f"application:{app}: not made yet: {why}"
                for app, why in sorted(held.items())
            ]
    raise ValueError(f"{name} no longer says {wanted} as a literal")


_CODE_NAME = re.compile(r"[\w./-]+(::\w+)*", re.ASCII)


def safe_case(ident: str) -> str:
    """A case as a public page may name it: file, class and function as the code
    has them, its parameters as a digest. A value is often in a parameter."""
    name, bracket, said = ident.partition("[")
    if not _CODE_NAME.fullmatch(name):
        name, bracket, said = "unnamed", "[", ident
    if not bracket:
        return name
    return (
        f"{name}[#{hashlib.sha256(said.removesuffix(']').encode()).hexdigest()[:12]}]"
    )


def tell_skips(reports: list[Path]) -> None:
    """Print every skip with its reason, and put them in the job's summary: a
    file with one case run and the rest skipped is green, so they are named."""
    lines = [
        f"SKIPPED {case.get('classname', '')}::{safe_case(case.get('name', ''))}: "
        f"{(skip.get('message') or '').strip() or 'no reason'}"
        for report in reports
        for case in ET.parse(report).iter("testcase")  # noqa: S314 # nosec B314 - our own CI junit
        if (skip := case.find("skipped")) is not None
    ]
    for line in lines:
        print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and lines:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("".join(f"- {line}\n" for line in lines))


def cases_by_file(files: list[str], reports: list[Path]) -> dict[str, list[ET.Element]]:
    """The junit cases of each of ``files``, whatever way a report names them."""
    wanted = {name.removesuffix(".py").replace("/", "."): name for name in files}
    held: dict[str, list[ET.Element]] = {name: [] for name in files}
    for report in reports:
        for case in ET.parse(report).iter("testcase"):  # noqa: S314 # nosec B314 - our own CI junit
            said = f"{case.get('classname', '')}.{case.get('name', '')}".split(".")
            found = {
                wanted.get(".".join(said[start:end]))
                for start in range(len(said))
                for end in range(start + 1, len(said) + 1)
            }
            for name in found - {None}:
                held[name].append(case)
    return held


def judge_files(
    files: list[str], reports: list[Path], repo: Path = REPO
) -> tuple[list[str], list[str]]:
    """(problems, files not run for want of equipment) of the junit files of a
    run: each test file of ``files`` ran a case, and each skip says why. That a
    file or a report is there proves nothing."""
    held = cases_by_file(files, reports)
    problems, not_run = [], []
    for name, cases in sorted(held.items()):
        # a file that defines no test and is in no report is a helper under a
        # test's name; imported tests are judged like any other
        if not cases and not _test_names(repo / name):
            continue
        if not cases:
            problems.append(f"{name}: in no report")
            continue
        skips = [
            (case.get("name", ""), (skip.get("message") or "").strip())
            for case in cases
            if (skip := case.find("skipped")) is not None
        ]
        # equipment the file declares and the run lacks: not run, never green
        needed = {
            said[0]: script[1]
            for said in skips
            if (script := NEEDS_RE.match(said[1]))
            and (repo / name).parent.joinpath(script[1]).is_file()
        }
        if needed:
            not_run.append(
                f"{name}: {len(needed)} of {len(cases)} cases need equipment "
                f"({', '.join(sorted(set(needed.values())))})"
            )
        if len(skips) == len(cases) and len(needed) < len(cases):
            if script := equipment_script(name, repo):
                not_run.append(f"{name}: needs equipment ({script})")
                continue
            problems.append(f"{name}: ran no case, all skipped: {skips[0][1]!r}")
        for case_name, why in skips:
            if case_name in needed:
                continue
            if why in ("", "unconditional skip"):
                problems.append(f"{name}::{case_name}: skipped without a reason")
            elif NO_DATABASE_RE.search(why):
                problems.append(f"{name}::{case_name}: no database for it: {why}")
    return problems, not_run


def run_packages(files: list[str], out: Path, repo: Path = REPO) -> int:
    """One pytest process per package: their helper modules share names."""
    by_package: dict[str, list[str]] = {}
    for name in files:
        by_package.setdefault(name.split("/")[1], []).append(name)
    out.mkdir(parents=True, exist_ok=True)
    problems, not_run = [], []
    for package, held in sorted(by_package.items()):
        environment = dict(os.environ)
        source = "".join(
            p.read_text(encoding="utf-8")
            for p in (repo / "packages" / package / "tests").glob("*.py")
        )
        # A package that names no platform login makes its own databases, and
        # needs the superuser under TEST_DATABASE_URL.
        if "TEST_PLATFORM_DATABASE_URL" not in source:
            admin = environment.get("TEST_MIGRATION_DATABASE_URL")
            if admin:
                environment["TEST_DATABASE_URL"] = admin
        junit = out / f"packages-junit-{package}.xml"
        print(f"::group::{package}", flush=True)
        code = subprocess.run(  # nosec B603 - fixed program
            [sys.executable, "-m", "pytest", "-p", "dotmac_commit_mark", *held,
             "-q", "-rs", f"--junitxml={junit}"],
            cwd=repo,
            env=environment,
            check=False,
        ).returncode  # fmt: skip
        print("::endgroup::", flush=True)
        found, waiting = judge_package(held, junit, repo)
        if code:
            found.append(f"{package}: pytest exit {code}")
        problems += found
        not_run += waiting
    tell_not_run(not_run)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def write_weights(reports: list[Path], repo: Path = REPO, path: Path = WEIGHTS) -> None:
    """Seconds per file from junit reports; a lane with no report is kept."""
    spec = importlib.util.spec_from_file_location(
        "_test_parts", Path(__file__).with_name("test_parts.py")
    )
    assert spec is not None and spec.loader is not None
    parts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parts)
    data = json.loads(path.read_text())
    for lane in LANES:
        times = parts.file_times(reports, discover(lane, repo))
        if times:
            data[lane] = {
                name: round(seconds, 1)
                for name, seconds in sorted(times.items())
                if seconds >= 1
            }
    data["_comment"] = (
        "Seconds per test file (files under 1s omitted). Used only to balance "
        "shards; a file missing here gets the default weight. Rewrite with: "
        "python3 scripts/ci_shard.py weights <junit files of a run>"
    )
    path.write_text(json.dumps(data, indent=1) + "\n")


def load_weights(lane: str, path: Path = WEIGHTS) -> dict[str, float]:
    return {k: float(v) for k, v in json.loads(path.read_text())[lane].items()}


def split(files: list[str], weights: dict[str, float], count: int) -> list[list[str]]:
    if count < 1:
        raise ValueError("shard count must be at least 1")
    loads = [0.0] * count
    shards: list[list[str]] = [[] for _ in range(count)]
    order = sorted(files, key=lambda f: (-weights.get(f, DEFAULT_WEIGHT), f))
    for name in order:
        index = min(range(count), key=lambda i: (loads[i], i))
        shards[index].append(name)
        loads[index] += weights.get(name, DEFAULT_WEIGHT)
    return [sorted(s) for s in shards]


def run_order(lane: str, name: str) -> tuple[int, tuple[str, ...]]:
    """Order files as the unsharded command line did.

    `tests/unit` ran before `tests/architecture`, and pytest sorts entries by name
    within a directory. Some tests depend on which modules earlier files already
    imported, so each shard keeps the original relative order.
    """
    roots = LANES[lane]["roots"]
    index = next(i for i, root in enumerate(roots) if name.startswith(root + "/"))
    return index, tuple(name.split("/"))


def plan(lane: str, count: int) -> list[list[str]]:
    shards = split(discover(lane), load_weights(lane), count)
    return [sorted(shard, key=lambda f: run_order(lane, f)) for shard in shards]


def verify(lane: str, count: int) -> list[str]:
    files = discover(lane)
    shards = split(files, load_weights(lane), count)
    problems = []
    flat = [f for shard in shards for f in shard]
    if len(flat) != len(set(flat)):
        problems.append("a file is assigned to more than one shard")
    if set(flat) != set(files):
        problems.append("shards do not cover every discovered file")
    if not files:
        problems.append("no test files discovered")
    if any(not s for s in shards):
        problems.append("an empty shard")
    return problems


def _nodes(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if NODE_RE.match(line.strip())
    ]


def _junit_cases(path: Path) -> int:
    return sum(1 for _ in ET.parse(path).iter("testcase"))  # noqa: S314 # nosec B314 - our own CI junit


# Parametrize ids that are not stable across two collections of the same tree.
# Named explicitly: a new drifting test must be added here deliberately.
DRIFTING_IDS = frozenset(
    {
        # ids embed bytes of a zip built at import time (carries a timestamp)
        "tests/unit/test_files.py::test_document_formats_are_recognised_by_content_signature",
        "tests/unit/test_files.py::test_excel_formats_are_recognised_by_content_signature",
        # ids=repr of object(): the id embeds a memory address
        "tests/unit/test_semantic_encoding.py::test_an_unencodable_value_is_refused_rather_than_stringified",
    }
)


def _pair_drifting_ids(
    missing: list[str], extra: list[str]
) -> tuple[list[str], list[str]]:
    """Cancel unmatched ids of DRIFTING_IDS functions that pair one-to-one."""
    keep_missing, keep_extra = list(missing), list(extra)
    for base in sorted(DRIFTING_IDS):
        gone = [n for n in keep_missing if n.split("[", 1)[0] == base]
        new = [n for n in keep_extra if n.split("[", 1)[0] == base]
        if gone and len(gone) == len(new):
            for old, replacement in zip(gone, new, strict=True):
                print(f"accepted drifting id: {old!r} ~ {replacement!r}")
            keep_missing = [n for n in keep_missing if n not in gone]
            keep_extra = [n for n in keep_extra if n not in new]
    return keep_missing, keep_extra


def gate(planned: Path, shard_dir: Path, lane: str) -> list[str]:
    """Return problems; empty means the shards ran exactly the planned set."""
    expected = _nodes(planned)
    problems: list[str] = []
    if not expected:
        return ["the unsharded collection is empty"]
    if len(expected) != len(set(expected)):
        problems.append("the unsharded collection holds a duplicate node id")
    node_files = sorted(shard_dir.glob(f"{lane}-nodeids-*.txt"))
    if not node_files:
        return [*problems, "no shard node-id files were found"]
    seen: dict[str, str] = {}
    for node_file in node_files:
        shard_nodes = _nodes(node_file)
        if not shard_nodes:
            problems.append(f"{node_file.name}: shard collected nothing")
        for node in shard_nodes:
            if node in seen:
                problems.append(
                    f"{node} collected by {seen[node]} and {node_file.name}"
                )
            seen[node] = node_file.name
        junit = shard_dir / node_file.name.replace("-nodeids-", "-junit-").replace(
            ".txt", ".xml"
        )
        if not junit.is_file():
            problems.append(f"{junit.name}: missing junit for {node_file.name}")
        elif _junit_cases(junit) < len(shard_nodes):
            problems.append(
                f"{junit.name}: {_junit_cases(junit)} testcases ran for "
                f"{len(shard_nodes)} collected node ids"
            )
    missing = sorted(set(expected) - set(seen))
    extra = sorted(set(seen) - set(expected))
    # Two test functions build a parametrize id from the process, so the same
    # test gets a different id on every collection. Pair such ids up per
    # function, log each pair, and leave everything else strict.
    missing, extra = _pair_drifting_ids(missing, extra)
    if missing:
        problems.append(
            f"{len(missing)} node ids dropped by sharding, e.g. {missing[:3]}"
        )
    if extra:
        problems.append(
            f"{len(extra)} node ids not in the unsharded set, e.g. {extra[:3]}"
        )
    return problems


def merge_junit(out: Path, inputs: list[Path]) -> None:
    root = ET.Element("testsuites")
    for item in inputs:
        document = ET.parse(item).getroot()  # noqa: S314 # nosec B314 - our own CI junit
        if document.tag == "testsuite":
            root.append(document)
        else:
            root.extend(list(document))
    ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    files = sub.add_parser("files")
    files.add_argument("lane", choices=sorted(LANES))
    files.add_argument("--shard", type=int, required=True, help="1-based")
    files.add_argument("--of", type=int, required=True)
    cases = sub.add_parser("case-shards")
    cases.add_argument("lane", choices=sorted(LANES))
    cases.add_argument("--of", type=int, required=True)
    check = sub.add_parser("verify")
    check.add_argument("lane", choices=sorted(LANES))
    check.add_argument("--of", type=int, required=True)
    gate_cmd = sub.add_parser("gate")
    gate_cmd.add_argument("lane", choices=sorted(LANES))
    gate_cmd.add_argument("--plan", type=Path, required=True)
    gate_cmd.add_argument("--shard-dir", type=Path, required=True)
    sub.add_parser("coverage")
    packages = sub.add_parser("run-packages")
    packages.add_argument("--out", type=Path, required=True)
    packages.add_argument("--files", type=Path, help="only the files listed here")
    ran = sub.add_parser("ran")
    ran.add_argument("--junit", type=Path, required=True)
    ran.add_argument("files", nargs="+")
    weights = sub.add_parser("weights")
    weights.add_argument("inputs", nargs="+", type=Path)
    merge = sub.add_parser("merge-junit")
    merge.add_argument("--out", type=Path, required=True)
    merge.add_argument("inputs", nargs="+", type=Path)
    args = parser.parse_args(argv)

    if args.cmd == "files":
        if not 1 <= args.shard <= args.of:
            parser.error("--shard must be within 1..--of")
        shard = plan(args.lane, args.of)[args.shard - 1]
        if not shard:
            print("empty shard", file=sys.stderr)
            return 1
        print("\n".join(shard))
        return 0
    if args.cmd == "case-shards":
        numbers = recording_shards(plan(args.lane, args.of))
        if not numbers:
            print("no shard records relationship cases", file=sys.stderr)
            return 1
        print(" ".join(map(str, numbers)))
        return 0
    if args.cmd == "verify":
        problems = verify(args.lane, args.of)
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    if args.cmd == "gate":
        problems = gate(args.plan, args.shard_dir, args.lane)
        reports = sorted(args.shard_dir.glob(f"{args.lane}-junit-*.xml"))
        found, not_run = judge_files(discover(args.lane), reports)
        tell_skips(reports)
        problems += found
        tell_not_run(not_run + not_made())
        for problem in problems:
            print(problem, file=sys.stderr)
        if not problems:
            print(
                f"{args.lane}: shards collected exactly the "
                f"{len(_nodes(args.plan))} planned node ids and each shard's junit "
                "holds at least as many testcases as it collected; every test "
                "file ran a case and every skip says why"
            )
        return 1 if problems else 0
    if args.cmd == "coverage":
        problems = coverage()
        for problem in problems:
            print(problem, file=sys.stderr)
        for lane, held in lanes().items():
            print(f"{lane}: {len(held)} files")
        print(f"all: {len(all_test_files())} files")
        return 1 if problems else 0
    if args.cmd == "run-packages":
        held = lanes()["packages"]
        if args.files:
            # a level run also takes files that have their own job in ci.yml
            held = args.files.read_text().split()
            known = {f for f in all_test_files() if f.startswith("packages/")}
            if not set(held) <= known:
                parser.error("--files names what is not a package test file")
        if not held:
            print("no package test files", file=sys.stderr)
            return 1
        return run_packages(held, args.out.resolve())
    if args.cmd == "ran":
        if not args.junit.is_file():
            print(f"{args.junit.name}: no junit was written", file=sys.stderr)
            return 1
        problems, not_run = judge_files(args.files, [args.junit])
        tell_skips([args.junit])
        # the job of its own has to give the result: equipment is no excuse here
        problems += not_run
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    if args.cmd == "weights":
        write_weights(args.inputs)
        return 0
    merge_junit(args.out, args.inputs)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
