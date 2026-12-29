"""What a test run proves about relationships: results and own cases.

**The result file** has one entry for each case of each relationship, and what
really ran::

    {"commit": sha, "run": id,
     "results": [{"id", "case", "commit", "kind", "property", "outcome"}],
     "passed": [ids], "failed": [ids], "no_record": [ids], "used": [ids]}

``commit`` is ``""`` for a tree with changes, which is no commit's. ``kind`` is
``general`` or ``own``; ``outcome`` is ``passed``, ``failed`` or ``no record``.
``property`` is empty for a case that only reads a declaration back. ``passed``
holds the ids of which every recorded case of a property passed and none
failed: whether those are all the properties that apply is for the register.

``used`` is the place for the relationships a run really used by a call, an
action or an event handler. Nothing fills it yet, so it is empty: "not used"
never means "unused".

**One run of a test run's shards** is joined by `joined`, which refuses a
missing, empty or cut-off file, another commit, another run and a changed tree.
Skipped tests are listed with their reasons (`skipped_tests`). The scenarios'
outcomes are read from the same run's commit-marked junit files
(`scenario_outcomes`), for the journeys::

    python -m dotmac_kernel.testing.case_results --commit SHA --run ID \
        --dir FOLDER --expect SHARD [--junit FILE ...] --out FILE

**An own case** is an object made with `own_case` in a module of
``tests.own_cases``; the register imports them, so a word in a text is none.
"""

from __future__ import annotations

import argparse
import fcntl
import importlib
import json
import os
import pkgutil
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET  # nosec B405 - our own reports
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from dotmac_kernel.testing.samples import NoSample

#: Where the run writes; unset, nothing is recorded or written.
PATH_VARIABLE: Final = "DOTMAC_CASE_RESULTS"
#: The one name of a run whose shards are joined; unset, each process's own.
RUN_VARIABLE: Final = "DOTMAC_CASE_RUN"
PASSED: Final = "passed"
FAILED: Final = "failed"
NO_RECORD: Final = "no record"
_KINDS: Final = ("general", "own")
#: The worse outcome of a case is the one kept.
_WORSE: Final = {PASSED: 0, NO_RECORD: 1, FAILED: 2}


# -- own cases ----------------------------------------------------------------
@dataclass(frozen=True)
class OwnCase:
    """A module's own case of one or more relationships. ``property`` is what it
    proves (``G1`` to ``G9``); ``plant`` takes the protection away."""

    id: str
    relationships: tuple[str, ...]
    property: str
    run: Callable[[Any], None]
    plant: Callable[[], AbstractContextManager[None]]


_OWN: dict[str, OwnCase] = {}


def own_case(
    id: str,
    *,
    relationships: Sequence[str],
    property: str,
    run: Callable[[Any], None],
    plant: Callable[[], AbstractContextManager[None]],
) -> OwnCase:
    """Declare an own case. An id is declared once."""
    if not id or not relationships or not property:
        raise ValueError("an own case has an id, relationships and a property")
    if id in _OWN:
        raise ValueError(f"own case declared twice: {id}")
    _OWN[id] = OwnCase(id, tuple(relationships), property, run, plant)
    return _OWN[id]


def own_cases(relationship_id: str = "") -> tuple[OwnCase, ...]:
    """The declared own cases, or those of one relationship."""
    return tuple(
        case
        for _, case in sorted(_OWN.items())
        if not relationship_id or relationship_id in case.relationships
    )


def load_own_cases(package: str = "tests.own_cases") -> tuple[OwnCase, ...]:
    """Import every module of ``package``. No package yet: no own cases. A
    module that doesn't import is an error, never an absent case."""
    try:
        found = importlib.import_module(package)
    except ModuleNotFoundError as error:
        if error.name != package:
            raise
        return own_cases()
    for module in pkgutil.iter_modules(found.__path__, f"{package}."):
        importlib.import_module(module.name)
    return own_cases()


# -- results ------------------------------------------------------------------
_RESULTS: dict[tuple[str, str], dict[str, str]] = {}


def record_result(
    relationship_id: str, case_id: str, outcome: str, *, property: str, kind: str
) -> None:
    if outcome not in (PASSED, FAILED, NO_RECORD) or kind not in _KINDS:
        raise ValueError(f"{case_id}: {outcome!r} of a {kind!r} case")
    _RESULTS[relationship_id, case_id] = {
        "id": relationship_id,
        "case": case_id,
        "kind": kind,
        "property": property,
        "outcome": outcome,
    }


@contextmanager
def recorded(
    relationship_id: str, case_id: str, *, property: str, kind: str = "general"
) -> Iterator[None]:
    """Record how the block ends; an error goes on to the caller."""
    outcome = FAILED
    try:
        yield
        outcome = PASSED
    except NoSample:
        outcome = NO_RECORD
        raise
    finally:
        record_result(relationship_id, case_id, outcome, property=property, kind=kind)


# -- the file -----------------------------------------------------------------
def _commit(root: Path) -> str:
    """The commit of a tree without changes, else ``""``."""

    def git(*words: str) -> str:
        return subprocess.run(  # noqa: S603 - our own words
            ["git", *words],  # noqa: S607 - the developer's git
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        ).stdout.strip()

    pages = (":!docs/RELATIONSHIPS.md", ":!docs/JOURNEYS.md")
    if git("status", "--porcelain", "--", ".", *pages):
        return ""
    return git("rev-parse", "HEAD")


def merged(held: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """``new`` with the entries of ``held``, which is of the same commit."""
    if held.get("commit") != new["commit"]:
        raise ValueError("result files of two commits are never joined")
    results = {(r["id"], r["case"]): r for r in held.get("results", ())}
    for r in new["results"]:
        before = results.get((r["id"], r["case"]))
        # a failure stays: a second run of a case doesn't wash it away
        if before is None or _WORSE[r["outcome"]] > _WORSE[before["outcome"]]:
            results[r["id"], r["case"]] = r
    failed = {r["id"] for r in results.values() if r["outcome"] == FAILED}
    ids: dict[str, set[str]] = {}
    for r in results.values():
        # a case that only reads a declaration back proves no property
        if r["property"]:
            ids.setdefault(r["id"], set()).add(r["outcome"])
    return {
        "commit": new["commit"],
        "run": new["run"],
        "results": [results[key] for key in sorted(results)],
        "used": sorted({*held.get("used", ()), *new["used"]}),
        "passed": sorted(
            i for i, said in ids.items() if said == {PASSED} and i not in failed
        ),
        "failed": sorted(failed),
        "no_record": sorted(
            {r["id"] for r in results.values() if r["outcome"] == NO_RECORD}
        ),
    }


def write(path: Path, root: Path) -> None:
    """Write this process's part. Processes of one run share the file; another
    run, or another commit, replaces it."""
    if not _RESULTS:
        return
    commit = _commit(root)
    run = (
        os.environ.get(RUN_VARIABLE)
        or os.environ.get("PYTEST_XDIST_TESTRUNUID")
        or uuid.uuid4().hex
    )
    new = {
        "commit": commit,
        "run": run,
        "results": [{**r, "commit": commit} for r in _RESULTS.values()],
        "used": [],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        held: dict[str, Any] = {"commit": commit}
        if path.is_file():
            found = json.loads(path.read_text("utf-8"))
            if found.get("run") == run and found.get("commit") == commit:
                held = found
        part = Path(f"{path}.part")
        part.write_text(json.dumps(merged(held, new), indent=1), "utf-8")
        part.replace(path)


# -- one run's shards ---------------------------------------------------------
def _read(path: Path) -> dict[str, Any]:
    """A shard's file, whole and with something in it: that it exists says
    nothing."""
    if not path.is_file():
        raise ValueError(f"{path.name}: a shard's result file is missing")
    try:
        said = json.loads(path.read_text("utf-8"))
    except ValueError:
        raise ValueError(f"{path.name}: empty or cut off") from None
    if (
        not isinstance(said, dict)
        or not said.get("results")
        or not isinstance(said.get("used"), list)
    ):
        raise ValueError(f"{path.name}: holds no result")
    return said


def _cases(report: Path, commit: str) -> list[ET.Element]:
    """The test cases of a junit file of a whole run of this commit. A run that
    stopped early carries no commit mark (`dotmac_commit_mark`)."""
    if not report.is_file():
        raise ValueError(f"{report.name}: a shard's junit file is missing")
    try:
        tree = ET.parse(report).getroot()  # noqa: S314  # nosec B314 - our own CI junit
    except ET.ParseError:
        raise ValueError(f"{report.name}: empty or cut off") from None
    marks = {
        p.get("value")
        for p in tree.findall(".//testsuite/properties/property")
        if p.get("name") == "commit"
    }
    if marks != {commit}:
        raise ValueError(f"{report.name}: not marked with this commit")
    found = list(tree.iter("testcase"))
    if not found:
        raise ValueError(f"{report.name}: no test ran")
    return found


def _module(case: ET.Element) -> str:
    return case.get("classname", "").replace(".", "/") + ".py"


def skipped_tests(reports: Sequence[Path], *, commit: str) -> dict[str, str]:
    """Every skipped test of the run, with the reason it gave."""
    found = {}
    for report in reports:
        for case in _cases(report, commit):
            said = case.find("skipped")
            if said is not None:
                found[f"{_module(case)}::{case.get('name', '')}"] = (
                    said.get("message") or "no reason given"
                )
    return dict(sorted(found.items()))


def joined(paths: Sequence[Path], *, commit: str, run: str) -> dict[str, Any]:
    """The one result of a run's shards. Each path is there, of ``commit`` and
    of ``run``, or nothing is joined."""
    if not commit or not run:
        raise ValueError("a join names its commit and its run")
    if not paths:
        raise ValueError("no result file to join: no record is not a result")
    held: dict[str, Any] = {"commit": commit}
    for path in paths:
        said = _read(path)
        if said.get("commit") == "":
            raise ValueError(f"{path.name}: of a changed tree, counts for nothing")
        if said.get("commit") != commit:
            raise ValueError(f"{path.name}: of another commit")
        if said.get("run") != run:
            raise ValueError(f"{path.name}: of another run")
        held = merged(held, said)
    return held


#: The test of one relationship; its parameter is the relationship's id.
_OF_ONE: Final = ("tests/test_every_kind.py", "test_every_relationship[")


def failed_relationships(reports: Sequence[Path], *, commit: str) -> set[str]:
    """The relationships whose own test failed or errored, whatever was
    recorded before: a tear-down fails after the record."""
    path, start = _OF_ONE
    return {
        name[len(start) : -1]
        for report in reports
        for case in _cases(report, commit)
        if _module(case) == path
        and (name := case.get("name", "")).startswith(start)
        and (case.find("failure") is not None or case.find("error") is not None)
    }


def scenario_outcomes(
    reports: Sequence[Path], *, commit: str, root: Path
) -> tuple[list[str], list[str]]:
    """(passed, failed) test ids of the scenarios in commit-marked junit files.
    A test with a skipped case is not passed in any of its cases."""
    passed: set[str] = set()
    failed: set[str] = set()
    skipped: set[str] = set()
    scenario: dict[str, bool] = {}
    for report in reports:
        for case in _cases(report, commit):
            path = _module(case)
            if path not in scenario:
                file = root / path
                scenario[path] = file.is_file() and (
                    path.startswith("tests/scenarios/")
                    or "mark.journey" in file.read_text("utf-8")
                )
            if not scenario[path]:
                continue
            ident = f"{path}::{case.get('name', '')}"
            if case.find("failure") is not None or case.find("error") is not None:
                failed.add(ident)
            elif case.find("skipped") is not None:
                skipped.add(ident.split("[", 1)[0])
            else:
                passed.add(ident)
    passed = {i for i in passed - failed if i.split("[", 1)[0] not in skipped}
    return sorted(passed), sorted(failed)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="join one run's result files")
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument(
        "--expect",
        type=int,
        nargs="+",
        required=True,
        help="the shards that run relationship cases",
    )
    parser.add_argument("--junit", type=Path, nargs="*", default=[])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    # every file there is joined, so that none is left out; the expected must be
    expected = [args.dir / f"case-results-{number}.json" for number in args.expect]
    found = sorted(set(expected) | set(args.dir.glob("case-results-*.json")))
    try:
        said = joined(found, commit=args.commit, run=args.run)
        passed, failed = scenario_outcomes(
            args.junit, commit=args.commit, root=Path.cwd()
        )
        skips = skipped_tests(args.junit, commit=args.commit)
        broken = failed_relationships(args.junit, commit=args.commit)
    except ValueError as error:
        print(f"not registered: {error}", file=sys.stderr)
        return 2
    said["passed"] = sorted({*said["passed"], *passed} - broken)
    said["failed"] = sorted({*said["failed"], *failed, *broken})
    said["skipped"] = skips
    for name, why in skips.items():
        print(f"SKIPPED {name}: {why}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(said, indent=1), "utf-8")
    print(
        f"joined {len(found)} result files: {len(said['passed'])} passed, "
        f"{len(said['failed'])} failed, {len(said['no_record'])} with no record"
    )
    return 0


__all__ = [
    "FAILED",
    "NO_RECORD",
    "PASSED",
    "PATH_VARIABLE",
    "RUN_VARIABLE",
    "OwnCase",
    "joined",
    "load_own_cases",
    "merged",
    "own_case",
    "own_cases",
    "record_result",
    "recorded",
    "scenario_outcomes",
    "skipped_tests",
    "write",
]


if __name__ == "__main__":
    sys.exit(main())
