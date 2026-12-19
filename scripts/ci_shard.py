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
  least as many testcases as the node ids it collected.
* ``merge-junit`` concatenates shard junit files so the existing evidence
  checks (which read one document) see the whole lane.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
import xml.etree.ElementTree as ET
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
    "unit": {"roots": ("tests/unit", "tests/architecture"), "exclude": ()},
    "integration": {
        "roots": ("tests",),
        "exclude": (
            "tests/unit",
            "tests/architecture",
            "tests/compatibility/test_browser_document_policy.py",
        ),
    },
}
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
    check = sub.add_parser("verify")
    check.add_argument("lane", choices=sorted(LANES))
    check.add_argument("--of", type=int, required=True)
    gate_cmd = sub.add_parser("gate")
    gate_cmd.add_argument("lane", choices=sorted(LANES))
    gate_cmd.add_argument("--plan", type=Path, required=True)
    gate_cmd.add_argument("--shard-dir", type=Path, required=True)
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
    if args.cmd == "verify":
        problems = verify(args.lane, args.of)
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    if args.cmd == "gate":
        problems = gate(args.plan, args.shard_dir, args.lane)
        for problem in problems:
            print(problem, file=sys.stderr)
        if not problems:
            print(
                f"{args.lane}: shards collected exactly the "
                f"{len(_nodes(args.plan))} planned node ids and each shard's junit "
                "holds at least as many testcases as it collected"
            )
        return 1 if problems else 0
    merge_junit(args.out, args.inputs)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
