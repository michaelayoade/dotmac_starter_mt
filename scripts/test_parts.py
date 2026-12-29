#!/usr/bin/env python3
# script-kind: developer-check
"""Split a commit's test files into parts by measured time. Standard library only.

    python3 -I scripts/test_parts.py --repo PATH --commit H --junit r1.xml ... \\
        --group database:6=tests/integration/,tests/migrations/ \\
        --group unit:10=tests/ [--limit-minutes 25] [--out DIR] [--check]

A group is the files one way of running takes: a name, a number of parts and
the folders or files it covers. A file goes to the first group that covers it.
Every test file of the commit must be in exactly one part, or stand (with its
reason) as not_run in tests/known_results.toml; otherwise the exit is 1.

Parts hold whole files. The longest file left goes to the lightest part, so the
same input gives the same parts. A file with no measurement counts as the
average measured file. Times are those of the junit files given, set-up
included. Exit 1 also when a part is expected over --limit-minutes; 2 when
something cannot be read.

Placing a file does not prove it runs: a marker can still deselect it, which
test_compare.py --full finds afterwards.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
import xml.etree.ElementTree as ET  # nosec B405 - our own reports
from pathlib import Path


def _compare():
    path = Path(__file__).with_name("test_compare.py")
    spec = importlib.util.spec_from_file_location("_test_compare", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compare = _compare()


def file_times(reports: list[Path], files: list[str]) -> dict[str, float]:
    """Seconds per file; a test seen in several reports counts once, at most."""
    modules = {path.removesuffix(".py").replace("/", "."): path for path in files}
    seen: dict[tuple[str, str], float] = {}
    for report in reports:
        for case in ET.parse(report).iter("testcase"):  # noqa: S314  # nosec B314
            key = (case.get("classname") or "", case.get("name") or "")
            seen[key] = max(seen.get(key, 0.0), float(case.get("time") or 0))
    times: dict[str, float] = {}
    for (classname, name), seconds in seen.items():
        # a class adds parts after the module; a skipped module has only a name
        parts = (classname or name).split(".")
        while parts and ".".join(parts) not in modules:
            parts.pop()
        if parts:
            path = modules[".".join(parts)]
            times[path] = times.get(path, 0.0) + seconds
    return times


def split(files: list[str], times: dict[str, float], count: int) -> list[list[str]]:
    """`count` parts of whole files, as even as longest-first makes them."""
    average = sum(times.values()) / len(times) if times else 1.0
    parts: list[list[str]] = [[] for _ in range(count)]
    loads = [0.0] * count
    for path in sorted(files, key=lambda p: (-times.get(p, average), p)):
        lightest = min(range(count), key=lambda i: (loads[i], len(parts[i]), i))
        parts[lightest].append(path)
        loads[lightest] += times.get(path, average)
    return [sorted(part) for part in parts]


def parse_group(said: str) -> tuple[str, int, list[str]]:
    head, separator, paths = said.partition("=")
    name, colon, count = head.partition(":")
    if not (separator and colon and name and count.isdigit() and int(count) > 0):
        raise ValueError(f"a group is name:parts=path[,path]: {said}")
    return name, int(count), [path for path in paths.split(",") if path]


def place(
    files: list[str], groups: list[tuple[str, int, list[str]]], excused: list[str]
) -> tuple[dict[str, list[str]], list[str], list[str]]:
    """Each file to its first group; the excused; those no group covers."""
    placed: dict[str, list[str]] = {name: [] for name, _, _ in groups}
    left_out, nowhere = [], []
    for path in files:
        if any(compare._covers(entry, path) for entry in excused):
            left_out.append(path)
            continue
        for name, _, paths in groups:
            if any(compare._covers(entry, path) for entry in paths):
                placed[name].append(path)
                break
        else:
            nowhere.append(path)
    return placed, left_out, nowhere


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--junit", type=Path, nargs="+", required=True)
    parser.add_argument("--group", action="append", required=True)
    parser.add_argument("--limit-minutes", type=float)
    parser.add_argument("--out", type=Path, help="write one file list per part")
    args = parser.parse_args(arguments)
    try:
        groups = [parse_group(said) for said in args.group]
        if len({name for name, _, _ in groups}) != len(groups):
            raise ValueError("two groups with one name")
        files = compare.test_files(args.repo, args.commit)
        if not files:
            raise ValueError(f"no test file in {args.commit}")
        times = file_times(args.junit, files)
        known = compare.read_known(args.repo, args.commit)
    except (OSError, ET.ParseError, ValueError) as exc:
        print(f"cannot split: {exc}", file=sys.stderr)
        return 2
    placed, left_out, nowhere = place(files, groups, list(known["not_run"]))
    average = sum(times.values()) / len(times) if times else 1.0
    new = [path for path in files if path not in times]
    print(f"{len(files)} test files of {args.commit}; {len(new)} not measured")
    assigned: list[str] = []
    too_long = []
    for name, count, _ in groups:
        for number, part in enumerate(split(placed[name], times, count), 1):
            minutes = sum(times.get(path, average) for path in part) / 60
            label = f"{name}-{number:02d}"
            print(f"{label}: {len(part)} files, expected {minutes:.1f} min")
            if args.limit_minutes and minutes > args.limit_minutes:
                too_long.append(label)
            assigned += part
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                (args.out / f"{label}.txt").write_text("".join(f"{p}\n" for p in part))
    for title, items in (("left out, listed", left_out), ("IN NO PART", nowhere)):
        print(f"{title}: {len(items)}")
        for path in items:
            print(f"  {path}")
    if too_long:
        print(f"over {args.limit_minutes:g} min: {', '.join(too_long)}")
    exact = sorted(assigned + left_out + nowhere) == sorted(files)
    if not exact:
        print("a file is missing or stands twice", file=sys.stderr)
    return 1 if nowhere or too_long or not exact else 0


if __name__ == "__main__":
    sys.exit(main())
