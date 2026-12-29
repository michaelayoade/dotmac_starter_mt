#!/usr/bin/env python3
# script-kind: developer-check
"""Compare two test runs by name and by cause. Standard library only.

    python3 -I scripts/test_compare.py --base b1.xml [b2.xml ...] \\
        --new n1.xml [n2.xml ...] --base-shards N --new-shards N \\
        --profile starter|sub|erp --repo PATH --trunk BRANCH \\
        --base-commit H --new-commit H [--full] [--json out.json] \\
        [--packages NAME]

The base must be an ancestor of the new commit and already on the trunk (the
branch joined into, one of TRUNKS): an earlier run of the same branch is not a
base. Every report file must carry the commit of its side (dotmac_commit_mark,
writes it). --full
asks git which test files the new commit holds, and each must have run in one of
the new report files. Without --full the result is a partial run.

What a project's own configuration leaves out of a run is named in the report
files. It is listed, and a name the base did not leave out exits 1. A file left
out that way still counts as not run by a --full run, unless it ran elsewhere or
the written list gives its reason.

Each side is the junit files of one run, one per shard. Exit 1 when there is a
new failure, a failure with another cause, a test that disappeared, a skip or a
left-out test the base did not have (every skip is listed with its reason), a
wrong database login, any other environment fault on either side, or a list
entry that no longer matches; 0 otherwise; 2 when a run is not all there
(shards, names, header counts) or cannot be read.

A cause is the exception and, where the traceback shows it, the statements of
the repository's own frames that led there.

The written list is tests/known_results.toml of the tested repository, as the
new commit holds it::

    [[failure]]   test = "...", cause = "...", reason = "..."
    [[skip]]      test = "...", cause = "...", reason = "..."
    [[not_run]]   test = "tests/e2e/" (file or folder), cause = "...", reason

A failure whose cause does not name the offender (a changed file behind a
pinned digest) also states ``files = { "path" = "<git object id>" }``, files or
folders as they were when listed. Once one differs at the new commit the
failure counts as new.

tests/failure_classes.toml, committed, gives each new failure its class (test,
cause, class, reason), read at HEAD since it is written after the run. A new
failure with no class or "open" is named so; every new failure still exits 1.
``--count-classes REPO ...`` prints the counts.

With --full every failure both sides share, every skip and every test file that
did not run must stand in it. It never excuses a new failure or another cause.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess  # nosec B404 - read-only git calls
import sys
import tomllib
import xml.etree.ElementTree as ET  # nosec B405 - our own runs' reports
from pathlib import Path

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

#: The only branches a run is compared against, by repository.
TRUNKS = {
    "starter": ("local/kernel-next", "main"),
    "sub": ("local/standard-install", "main"),
    "erp": ("local/standard-install", "main"),
}

#: Of several parts of one test: failure beats pass, pass beats skip.
_WEIGHT = {"skipped": 0, "passed": 1, "failed": 2}
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
#: A parameter written out as bytes: other bytes on every run.
_BYTES = re.compile(r"\[[^\]]*\\x[0-9a-fA-F]{2}.*\]")
_AMOUNT = re.compile(r"\d[.,]\d|\d{3}")
_NORMAL = [
    (_UUID, "<id>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<addr>"),
    (re.compile(r"\b\d{4}-\d\d-\d\d([ T][\d:.]{5,}(Z|[+-]\d\d:?\d\d)?)?"), "<time>"),
    (re.compile(r"\b\d\d:\d\d:\d\d(\.\d+)?\b"), "<time>"),
    (re.compile(r"(?<![\d.,])((25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
                r"(25[0-5]|2[0-4]\d|1?\d?\d)(:\d+)?(?![.,]?\d)"), "<host>"),
    (re.compile(r"\b(localhost|port )[: ]?\d+"), "<host>"),
    # where a checkout or a virtualenv happens to stand
    (re.compile(r"(?<![\w.])(/[\w.@+~-]+){2,}/"), ""),
    # an id has a letter in it: a long number may be an amount and is kept
    (re.compile(r"(?<=[_-])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{8,}\b"), "<id>"),
    (re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,}\b"), "<id>"),
    # no login or password from an error text reaches the output
    (re.compile(r"://[^\s'\"]*@"), "://<login>@"),
    (re.compile(r"\bfor user (\"[^\"]*\"|'[^']*')"), "for user <login>"),
    (re.compile(r"(?i)\b(user|password|passwd|pwd|secret|token|api_?key)="
                r"('[^']*'|\"[^\"]*\"|[^\s,;&)]+)"), r"\1=<hidden>"),
    (re.compile(r"(?i)(['\"](user|password|passwd|secret|token|api_?key)['\"]\s*:\s*)"
                r"('[^']*'|\"[^\"]*\")"), r"\1<hidden>"),
]  # fmt: skip
#: What says the copy or the machine was at fault. Such a failure is still
#: counted where it belongs; it is also listed here.
ENVIRONMENT = {
    "missing tag": r"tag is visible|neither tagged|fetch tag|unknown revision|"
    r"bad revision|not a valid object name",
    "missing module": r"ModuleNotFoundError|No module named|"
    r"ImportError: cannot import name|cannot load library",
    "login": r"password authentication failed|permission denied to set parameter|"
    r"must be superuser|is not permitted to log in",
    "connection": r"connection (to server )?.*(refused|failed)|could not connect|"
    r"Connection refused|Network is unreachable",
    "memory": r"MemoryError|Cannot allocate memory|OOMKilled|out of memory",
}


def normalise(text: str) -> str:
    for pattern, replacement in _NORMAL:
        text = pattern.sub(replacement, text)
    return " ".join(text.split())


#: A leading type name: dotted, or plain and named like an exception.
_TYPE = re.compile(
    r"^(?:(?:\w+\.)+([A-Z]\w*)|(\w*(?:Error|Exception|Exit|Interrupt|Warning)|Failed))"
    r"(?::\s*|$)"
)


def hide_logins(text: str) -> str:
    for pattern, replacement in _NORMAL:
        if "login>" in replacement or "hidden>" in replacement:
            text = pattern.sub(replacement, text)
    return text


def cause_of(message: str, body: str) -> str:
    """The exception type and its message, without what differs run to run.

    Traceback styles write the type differently (dotted, twice, or not at all
    for a bare assert): it is written here once, by its last part.
    """
    said = [line[1:].strip() for line in body.splitlines() if line.startswith("E ")]
    said = said or [line.strip() for line in message.strip().splitlines()] or [""]
    first = said[0]
    trailer = re.findall(r"^\S+:\d+: (\w+(?:\.\w+)*)$", body, re.M)
    kind = trailer[-1].rsplit(".", 1)[-1] if trailer else ""
    while found := _TYPE.match(first) or (
        kind and re.match(rf"^(?:\w+\.)*({re.escape(kind)})(?::\s*|$)", first)
    ):
        kind = next(name for name in found.groups() if name)
        first = first[found.end() :]
    if not kind and first.startswith("assert "):
        kind = "AssertionError"
    if kind:
        first = f"{kind}: {first}"
    # a wrong amount said further down is part of the cause
    amounts = _in_one_order([line for line in said[1:] if _AMOUNT.search(line)])
    # "assert ok()" and "assert other()" both say "assert False"
    if reached := statements(body):
        amounts.append("at " + " / ".join(reached))
    return normalise(" | ".join([first, *amounts]))


def _in_one_order(lines: list[str]) -> list[str]:
    """pytest writes the differing items of two dicts in set order, which is
    another one on every run; those lines are sorted, where they stand."""
    pairs = sorted(line for line in lines if _PAIR.match(line))
    return [pairs.pop(0) if _PAIR.match(line) else line for line in lines]


_PAIR = re.compile(r"^\{.*\} != \{.*\}$")


#: "file:12: in name" (short style, the statement follows) or "file:12: Type"
#: (long style, the statement stood above, marked with ">").
_FRAME = re.compile(r"^(\S+?):\d+:(?: (in \S+))?")


def statements(body: str) -> list[str]:
    """The statements of the repository's own frames, the same in both styles.

    A library's frames (absolute paths) differ with the installed version.
    """
    found: list[str] = []
    marked = None
    lines = body.splitlines()
    for index, line in enumerate(lines):
        if line.startswith(">"):
            marked = line[1:].strip()
        elif frame := _FRAME.match(line):
            path, short = frame.groups()
            if short and index + 1 < len(lines):
                after = lines[index + 1]
                statement = after.strip() if after.startswith("    ") else None
            else:
                statement = marked
            marked = None
            if statement and not path.startswith("/") and statement not in found:
                found.append(statement)
    return found


def environment_kind(cause: str, body: str) -> str | None:
    said = "\n".join(line for line in body.splitlines() if line.startswith("E "))
    for kind, pattern in ENVIRONMENT.items():
        if re.search(pattern, f"{cause}\n{said}", re.I):
            return kind
    return None


def check_counts(path: Path, suite: ET.Element) -> None:
    """The header says what the run did; the file must hold all of it."""
    cases = list(suite.iter("testcase"))
    marks = {"failure": set(), "error": set(), "skipped": set()}
    held = dict.fromkeys(marks, 0)
    for case in cases:
        name = (case.get("classname"), case.get("name"))
        for child in case:
            if child.tag in marks:
                marks[child.tag].add(name)
                held[child.tag] += 1
    # pytest writes a failing test with a failing teardown twice, counted once
    twice = len(marks["failure"] & marks["error"])
    wanted = {
        "tests": len(cases) - twice,
        "failures": held["failure"],
        "errors": held["error"],
        "skipped": held["skipped"],
    }
    for key, value in wanted.items():
        if suite.get(key) != str(value):
            raise ValueError(
                f"{path.name}: the header says {key}={suite.get(key)}, "
                f"the file holds {value}"
            )


def check_mark(path: Path, root: ET.Element, commit: str) -> None:
    """The file must say it was made at this commit, and at no other."""
    said = {
        item.get("value")
        for item in root.findall(".//testsuite/properties/property")
        if item.get("name") == "commit"
    }
    if said != {commit}:
        raise ValueError(f"{path.name}: does not carry the commit {commit}")


def left_out(paths: list[Path], name: str = "left_out") -> set[str]:
    """What the runs left out, as their marks name it."""
    return {
        item.get("value") or ""
        for path in paths
        for item in ET.parse(path)  # noqa: S314  # nosec B314 - our own runs
        .getroot()
        .findall(".//testsuite/properties/property")
        if item.get("name") == name
    }


def read_run(
    paths: list[Path], shards: int, commit: str | None = None
) -> tuple[dict[str, dict], dict]:
    if len(paths) != shards or len({p.resolve() for p in paths}) != shards:
        raise ValueError(f"{shards} shards expected, {len(set(paths))} report files")
    tests: dict[str, dict] = {}
    numbered: dict[str, dict[str, int]] = {}
    seconds, hosts, stamps = 0.0, set(), []
    for path in sorted(paths):
        root = ET.parse(path).getroot()  # noqa: S314  # nosec B314 - our own runs
        suites = list(root.iter("testsuite"))
        if not suites:
            raise ValueError(f"{path.name}: no test suite")
        if commit is not None:
            check_mark(path, root, commit)
        for suite in suites:
            check_counts(path, suite)
            seconds += float(suite.get("time") or 0)
            hosts.add(suite.get("hostname") or "unknown")
            stamps.append(suite.get("timestamp") or "")
        for case in root.iter("testcase"):
            if not case.get("name"):
                raise ValueError(f"{path.name}: a test case without a name")
            raw = "::".join(
                part for part in (case.get("classname"), case.get("name")) if part
            )
            # a parameter made of a fresh id or of bytes would be a new test
            # every run: such names are numbered in the order they are written
            stable = _BYTES.sub("[<bytes>]", _UUID.sub("<id>", raw))
            name = stable
            if stable != raw:
                seen = numbered.setdefault(stable, {})
                name = f"{stable}#{seen.setdefault(raw, len(seen) + 1)}"
            name = hide_logins(name)
            found = {"status": "passed", "cause": "", "environment": None}
            for child in case:
                if child.tag in ("failure", "error"):
                    body = child.text or ""
                    cause = cause_of(child.get("message") or "", body)
                    found = {
                        "status": "failed",
                        "cause": cause,
                        "environment": environment_kind(cause, body),
                    }
                    break
                if child.tag == "skipped":
                    found["status"] = "skipped"
                    found["cause"] = normalise(child.get("message") or "")
            # one name can be reported more than once: the weightiest stands
            old = tests.get(name)
            if old is None or _WEIGHT[found["status"]] > _WEIGHT[old["status"]]:
                tests[name] = found
    if not tests:
        raise ValueError("no test case in " + ", ".join(p.name for p in paths))
    return tests, {
        "tests": len(tests),
        "seconds": round(seconds, 1),
        "machine": ", ".join(sorted(hosts)),
        "started": min(stamps, default=""),
    }


def skips(base: dict[str, dict], run: dict[str, dict]) -> tuple[list, list]:
    """Every test skipped in the new run, and those the base did not skip."""
    listed = [
        {"test": name, "cause": test["cause"] or "no reason given"}
        for name, test in sorted(run.items())
        if test["status"] == "skipped"
    ]
    fresh = [
        item for item in listed if base.get(item["test"], {}).get("status") != "skipped"
    ]
    return listed, fresh


def compare(base: dict[str, dict], new: dict[str, dict]) -> dict:
    result: dict = {
        "new_failures": [],
        "solved": [],
        "other_cause": [],
        "disappeared": sorted(base.keys() - new.keys()),
        "now_skipped": [],
        "same_failures": 0,
        "shared_failures": [],
        "wrong_login": [],
        "environment": [],
    }
    for name in sorted(new):
        after, before = new[name], base.get(name)
        failed_before = before is not None and before["status"] == "failed"
        if after["status"] == "failed":
            entry = {"test": name, "cause": after["cause"]}
            if after["environment"] == "login":
                # the run's fault, not the code's
                result["wrong_login"].append(entry)
            elif not failed_before:
                result["new_failures"].append(entry)
            elif before["cause"] != after["cause"]:
                result["other_cause"].append({**entry, "was": before["cause"]})
            else:
                result["same_failures"] += 1
                result["shared_failures"].append(entry)
        elif after["status"] == "skipped":
            if before is not None and before["status"] != "skipped":
                result["now_skipped"].append(name)
        elif failed_before:
            result["solved"].append(name)
    for side, run in (("base", base), ("new", new)):
        result["environment"] += [
            {
                "test": name,
                "side": side,
                "kind": run[name]["environment"],
                "cause": run[name]["cause"],
            }
            for name in sorted(run)
            if run[name]["environment"] not in (None, "login")
        ]
    return result


def git(repo: Path, *arguments: str) -> str:
    """One read-only git call; anything but success ends the comparison."""
    done = subprocess.run(  # nosec B603 B607 - fixed program, caller's names
        ["git", "-C", str(repo), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        raise ValueError(f"git {arguments[0]} failed for {arguments[-1]}")
    return done.stdout.strip()


def commit_of(repo: Path, name: str) -> str:
    return git(repo, "rev-parse", "--verify", "--end-of-options", f"{name}^{{commit}}")


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return git(repo, "merge-base", older, newer) == older


def checked_commits(
    repo: Path, base: str, new: str, trunk: str, full: bool
) -> tuple[str, str]:
    """The full hashes, once the base is shown to be a base for the new one."""
    base, new, trunk = (commit_of(repo, name) for name in (base, new, trunk))
    if base == new or not is_ancestor(repo, base, new):
        raise ValueError(f"base {base} is not an ancestor of new {new}")
    if not is_ancestor(repo, base, trunk):
        raise ValueError(
            f"base {base} is not on the trunk: it is a commit of the branch being "
            f"compared (new {new})"
        )
    if full and is_ancestor(repo, new, trunk):
        raise ValueError(f"new {new} is already on the trunk: name the branch joined")
    return base, new


def test_files(repo: Path, commit: str) -> list[str]:
    """The test files that belong to a commit, as git holds them."""
    listed = git(repo, "ls-tree", "-r", "-z", "--name-only", commit).split("\0")
    return [
        path
        for path in listed
        if "tests" in path.split("/")[:-1]
        and re.fullmatch(r"test_\w+\.py", path.rsplit("/", 1)[-1])
    ]


def ran(run: dict[str, dict], path: str) -> bool:
    """Whether at least one test of this file ran."""
    module = path.removesuffix(".py").replace("/", ".")
    return any(
        test["status"] != "skipped"
        for name, test in run.items()
        if name.startswith((f"{module}::", f"{module}."))
    )


#: Where a tested repository keeps its written list.
KNOWN = "tests/known_results.toml"
_KINDS = ("failure", "skip", "not_run")


def read_known(repo: Path, commit: str) -> dict[str, dict[str, dict]]:
    """The list as the commit holds it; each name once, with cause and reason."""
    known: dict[str, dict[str, dict]] = {kind: {} for kind in _KINDS}
    if not git(repo, "ls-tree", "--name-only", commit, "--", KNOWN):
        return known
    try:
        said = tomllib.loads(git(repo, "show", f"{commit}:{KNOWN}"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{KNOWN} at {commit[:12]}: not TOML: {exc}") from None
    if said.keys() - set(_KINDS):
        raise ValueError(f"{KNOWN}: only [[failure]], [[skip]] and [[not_run]]")
    for kind, entries in said.items():
        if not isinstance(entries, list) or not all(
            isinstance(entry, dict) for entry in entries
        ):
            raise ValueError(f"{KNOWN}: {kind} must be [[{kind}]] entries")
        for entry in entries:
            if not all(
                isinstance(entry.get(key), str) and entry[key].strip()
                for key in ("test", "cause", "reason")
            ):
                raise ValueError(f"{KNOWN}: a {kind} without test, cause or reason")
            if entry["test"] in known[kind]:
                raise ValueError(f"{KNOWN}: {entry['test']} stands twice")
            known[kind][entry["test"]] = entry
    return known


def _covers(entry: str, path: str) -> bool:
    return path == entry or (entry.endswith("/") and path.startswith(entry))


#: Why a run failed anew, written after it. A class never turns it into a pass.
CLASSES = "tests/failure_classes.toml"
_CLASS_NAMES = ("avoidable", "defect", "infrastructure", "open")


def read_classes(repo: Path, commit: str = "HEAD") -> list[dict]:
    """The committed classes of new failures."""
    if not git(repo, "ls-tree", "--name-only", commit, "--", CLASSES):
        return []
    try:
        said = tomllib.loads(git(repo, "show", f"{commit}:{CLASSES}"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{CLASSES}: not TOML: {exc}") from None
    entries = said.get("class", [])
    if said.keys() - {"class"} or not isinstance(entries, list):
        raise ValueError(f"{CLASSES}: only [[class]] entries")
    for entry in entries:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(key), str) and entry[key].strip()
            for key in ("test", "cause", "class", "reason")
        ):
            raise ValueError(f"{CLASSES}: an entry without test, cause, class, reason")
        if entry["class"] not in _CLASS_NAMES:
            raise ValueError(f"{CLASSES}: class is one of {', '.join(_CLASS_NAMES)}")
    return entries


def classify(result: dict, classes: list[dict]) -> None:
    said = {(e["test"], e["cause"]): e for e in classes}
    counts = dict.fromkeys((*_CLASS_NAMES, "no class"), 0)
    for key in ("new_failures", "wrong_login"):
        items = []
        for item in result[key]:
            entry = said.get((item["test"], item["cause"]))
            counts[entry["class"] if entry else "no class"] += 1
            reason = f"{entry['class']}: {entry['reason']}" if entry else "NO CLASS"
            items.append({**item, "reason": reason})
        result[key] = items
    result["new_failure_classes"] = counts


def count_classes(repositories: list[str]) -> int:
    for name in repositories:
        try:
            found = [e["class"] for e in read_classes(Path(name))]
        except (OSError, ValueError) as exc:
            print(f"cannot count {name}: {exc}", file=sys.stderr)
            return 2
        said = ", ".join(f"{c} {found.count(c)}" for c in _CLASS_NAMES)
        print(f"{Path(name).resolve().name}: {said}")
    return 0


def changed_entries(before: dict, now: dict) -> list[str]:
    """The entries of the new list that the base's list did not hold so."""
    return sorted(
        f"{kind} {name}: {entry['cause']} ({entry['reason']})"
        for kind, entries in now.items()
        for name, entry in entries.items()
        if before[kind].get(name) != entry
    )


def changed_pins(repo: Path, commit: str, known: dict) -> dict[str, list[str]]:
    """Listed failures whose pinned files are no longer the ones listed."""
    found = {}
    for name, entry in known["failure"].items():
        pinned = entry.get("files", {})
        if not isinstance(pinned, dict) or not all(
            isinstance(value, str) for value in pinned.values()
        ):
            raise ValueError(f"{KNOWN}: {name}: files is a table of path = id")
        changed = sorted(
            path
            for path, wanted in pinned.items()
            if git(repo, "ls-tree", "--format=%(objectname)", commit, "--", path)
            != wanted
        )
        if changed:
            found[name] = changed
    return found


def apply_known(
    result: dict,
    known: dict,
    base: dict[str, dict],
    run: dict[str, dict],
    missing: list[str],
    full: bool,
    moved: dict[str, list[str]] | None = None,
) -> None:
    """Take from the findings only what the base also had, with the same cause.

    A skip the base did not have is never excused, nor a file that ran in it.
    """

    def listed(kind: str, item: dict) -> str | None:
        entry = known[kind].get(item["test"])
        return entry["reason"] if entry and entry["cause"] == item["cause"] else None

    stale = []
    moved = moved or {}
    # the same words for other bytes: a new failure
    for item in [i for i in result["shared_failures"] if i["test"] in moved]:
        result["shared_failures"].remove(item)
        result["same_failures"] -= 1
        cause = f"{item['cause']} | listed files changed: "
        result["new_failures"].append(
            {**item, "cause": cause + ", ".join(moved[item["test"]])}
        )
    for kind, status in (("failure", "failed"), ("skip", "skipped")):
        for name, entry in known[kind].items():
            now = run.get(name)
            if now is None and not full:
                continue  # a partial run says nothing about a test it left out
            said = now and (now["status"], now["cause"] or "no reason given")
            if said != (status, entry["cause"]):
                stale.append(f"{kind} {name}")
    skipped = {item["test"]: item for item in result["skips"]}
    reasoned = {name for name, item in skipped.items() if listed("skip", item)}
    result["shared_failures"] = [
        {**item, "reason": listed("failure", item) or "NOT IN THE LIST"}
        for item in result["shared_failures"]
    ]
    result["shared_without_reason"] = [
        item["test"]
        for item in result["shared_failures"]
        if full and item["reason"] == "NOT IN THE LIST"
    ]
    result["skips_without_reason"] = [
        name for name in skipped if full and name not in reasoned
    ]
    files_not_run, listed_files = [], []
    for path in missing:
        reason = next(
            (
                f"{entry['cause']}: {entry['reason']}"
                for name, entry in known["not_run"].items()
                if _covers(name, path) and not ran(base, path)
            ),
            None,
        )
        if reason:
            listed_files.append({"test": path, "cause": reason})
        else:
            files_not_run.append(path)
    result["files_not_run"] = files_not_run
    result["not_run_listed"] = listed_files
    if full:
        stale += [
            f"not_run {name}"
            for name in known["not_run"]
            if not any(_covers(name, path) for path in missing)
        ]
    result["stale_entries"] = sorted(stale)


def text_of(header: dict, result: dict, shown: int = 20) -> str:
    lines = [f"trunk: {header['trunk']['name']} {header['trunk']['commit']}"]
    for side in ("base", "new"):
        facts = header[side]
        lines.append(
            f"{side}: commit {facts['commit']}, packages {facts['packages']}, "
            f"{facts['machine']}, {facts['seconds']}s, {facts['tests']} tests"
        )
    lines.append(f"failing in both with the same cause: {result['same_failures']}")
    for key in (
        "shared_failures",
        "new_failures",
        "wrong_login",
        "other_cause",
        "disappeared",
        "now_skipped",
        "new_skips",
        "skips",
        "new_left_out",
        "left_out",
        "folders_not_run",
        "solved",
        "environment",
        "shared_without_reason",
        "skips_without_reason",
        "stale_entries",
        "list_entries_added_or_changed",
        "not_run_listed",
        "files_not_run",
    ):
        items = result[key]
        lines.append(f"{key.replace('_', ' ')}: {len(items)}")
        # what stands by a written reason is named whole: these are never cut
        whole = (
            "shared_failures",
            "skips",
            "left_out",
            "not_run_listed",
            "list_entries_added_or_changed",
        )
        limit = len(items) if key in whole else shown
        for item in items[:limit]:
            if isinstance(item, str):
                lines.append(f"  {item}")
            else:
                kind = f"[{item['side']}: {item['kind']}] " if "kind" in item else ""
                reason = f" ({item['reason']})" if "reason" in item else ""
                lines.append(f"  {kind}{item['test']}: {item['cause']}{reason}")
        if len(items) > limit:
            lines.append(f"  ... {len(items) - limit} more in the JSON")
    return "\n".join(lines)


def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments[:1] == ["--count-classes"]:
        return count_classes(arguments[1:])
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", type=Path, nargs="+", required=True)
    parser.add_argument("--new", type=Path, nargs="+", required=True)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--profile", choices=("starter", "sub", "erp"), required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--trunk", required=True, help="the branch joined into")
    parser.add_argument("--full", action="store_true")
    for side in ("base", "new"):
        parser.add_argument(f"--{side}-commit", required=True)
        parser.add_argument(f"--{side}-packages")
    parser.add_argument("--packages", default="not given")
    for side in ("base", "new"):
        parser.add_argument(f"--{side}-shards", type=int, required=True)
    args = parser.parse_args(arguments)
    try:
        if args.trunk not in TRUNKS[args.profile]:
            raise ValueError(
                f"{args.trunk} is not a trunk of {args.profile}: "
                f"{', '.join(TRUNKS[args.profile])}"
            )
        trunk = commit_of(args.repo, f"refs/heads/{args.trunk}")
        args.base_commit, args.new_commit = checked_commits(
            args.repo, args.base_commit, args.new_commit, trunk, args.full
        )
        files = test_files(args.repo, args.new_commit) if args.full else []
        if args.full and not files:
            raise ValueError(f"no test file in {args.new_commit}")
        sides = {
            side: read_run(
                getattr(args, side),
                getattr(args, f"{side}_shards"),
                getattr(args, f"{side}_commit"),
            )
            for side in ("base", "new")
        }
        known = read_known(args.repo, args.new_commit)
        known_before = read_known(args.repo, args.base_commit)
        classes = read_classes(args.repo)
        moved = changed_pins(args.repo, args.new_commit, known)
    except (OSError, ET.ParseError, ValueError) as exc:
        print(f"cannot compare: {exc}", file=sys.stderr)
        return 2
    header = {
        side: {
            **facts,
            "commit": getattr(args, f"{side}_commit"),
            "packages": getattr(args, f"{side}_packages") or args.packages,
        }
        for side, (_, facts) in sides.items()
    }
    header["trunk"] = {"name": args.trunk, "commit": trunk}
    result = compare(sides["base"][0], sides["new"][0])
    result["skips"], result["new_skips"] = skips(sides["base"][0], sides["new"][0])
    before = left_out(args.base)
    now = left_out(args.new)
    result["left_out"] = sorted(now)
    result["folders_not_run"] = sorted(left_out(args.new, "folder_not_run"))
    result["new_left_out"] = sorted(now - before)
    run = sides["new"][0]
    missing = [path for path in files if not ran(run, path)]
    apply_known(result, known, sides["base"][0], run, missing, args.full, moved)
    result["list_entries_added_or_changed"] = changed_entries(known_before, known)
    classify(result, classes)
    if args.json:
        args.json.write_text(json.dumps({"header": header, **result}, indent=1))
    print(text_of(header, result))
    counted = result["new_failure_classes"].items()
    print("new failures by class: " + ", ".join(f"{k} {v}" for k, v in counted))
    worse = (
        "new_failures",
        "other_cause",
        "disappeared",
        "now_skipped",
        "new_skips",
        "environment",
        "new_left_out",
        "wrong_login",
        "stale_entries",
        "shared_without_reason",
        "skips_without_reason",
        "files_not_run",
    )
    if result["not_run_listed"]:
        print(f"not run, listed: {len(result['not_run_listed'])} test files")
    if args.full:
        print(f"full run: {len(files)} test files of {args.new_commit}")
    else:
        print("partial run: not proof for joining")
    return 1 if any(result[key] for key in worse) else 0


if __name__ == "__main__":
    sys.exit(main())
