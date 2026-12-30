"""`dotmac-app-check APP`: what differs from the Starter standard."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from dotmac_app_check import baseline as known
from dotmac_app_check import checks, database, imported, numbers, scripts
from dotmac_app_check.source import App, CheckFailed, checkout

HERE = Path(__file__).resolve().parent
#: Differences found by a text pattern rather than read exactly.
ESTIMATES = frozenset({"own-code", "raw-element"})


def load_rules(path: Path = HERE / "rules.toml") -> dict:
    return tomllib.loads(path.read_text("utf-8"))


def load_standard(path: Path = HERE / "standard.json") -> dict:
    return json.loads(path.read_text("utf-8"))


def table(
    jobs: list[checks.Job], findings: list[checks.Finding], old_lines: int
) -> str:
    lines = [
        f"{'Job':<18}{'module used':<13}{'files (est.)':>13}{'lines (est.)':>14}"
        f"{'calls (est.)':>14}  moved"
    ]
    for job in jobs:
        lines.append(
            f"{job.name:<18}{'yes' if job.used else 'no':<13}{job.files:>13}"
            f"{job.lines:>14}{job.places:>14}  {'yes' if job.moved else 'no'}"
        )
    lines.append(
        f"Jobs moved: {sum(j.moved for j in jobs)} of {len(jobs)}. "
        f"Old lines left: about {old_lines} (a line counted once)."
    )
    groups: dict[tuple[str, str], list[checks.Finding]] = defaultdict(list)
    for item in findings:
        if item.rule != "own-code":
            groups[(item.check, item.rule)].append(item)
    lines.append(
        "Estimates (est.): lines of the definitions that match a job's signature; "
        "calls are places elsewhere that still use them."
    )
    lines.append("")
    lines.append(f"{'Check':<12}{'difference':<26}{'items':>7}{'count':>8}")
    for (check, rule), items in sorted(groups.items()):
        label = f"{rule} (est.)" if rule in ESTIMATES else rule
        lines.append(
            f"{check:<12}{label:<26}{len(items):>7}{sum(i.count for i in items):>8}"
        )
    return "\n".join(lines)


def script_table(found: list[scripts.Script], rules: dict) -> str:
    counts = Counter(s.kind for s in found)
    lines = [f"{'Script kind':<18}{'count':>6}  belongs in"]
    for kind in rules["scripts"]["kind"]:
        lines.append(f"{kind['id']:<18}{counts[kind['id']]:>6}  {kind['means']}")
    lines.append(
        f"{scripts.UNCLASSIFIED:<18}{counts[scripts.UNCLASSIFIED]:>6}  "
        "no evidence, or evidence for two kinds"
    )
    lines.append(f"Scripts and entry points: {len(found)}.")
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dotmac-app-check", description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("--git-ref", help="check this commit, not the working files")
    parser.add_argument("--json", type=Path, help="write the full report here")
    parser.add_argument("--baseline", type=Path, help="default: in the app")
    parser.add_argument("--against", type=Path, help="an earlier baseline")
    change = parser.add_mutually_exclusive_group()
    change.add_argument("--record", action="store_true", help="write it, once")
    change.add_argument("--shrink", action="store_true", help="remove fixed entries")
    change.add_argument(
        "--record-check",
        metavar="CHECK",
        help="add one check that did not exist when the list was written, once",
    )
    parser.add_argument(
        "--import-routes",
        metavar="MODULE:APP",
        help="import the app and read its real route table (runs the app's code)",
    )
    parser.add_argument(
        "--run-export-test",
        action="store_true",
        help="run the app's own export test (runs the app's code); without a "
        "pass the Exports job is not used",
    )
    parser.add_argument(
        "--python", default=sys.executable, help="the app's interpreter for those"
    )
    parser.add_argument(
        "--database",
        action="store_true",
        help="compare APP_CHECK_DATABASE_URL with APP_CHECK_STARTER_DATABASE_URL "
        "(disposable test databases)",
    )
    parser.add_argument(
        "--columns",
        action="store_true",
        help="read the number columns of the freshly migrated test database "
        "named by APP_CHECK_DATABASE_URL",
    )
    return parser


def run(args: argparse.Namespace) -> int:
    rules, standard = load_rules(), load_standard()
    with checkout(args.app, args.git_ref) as root:
        app = App(root, rules)
        if args.columns:
            url = os.environ.get("APP_CHECK_DATABASE_URL")
            if not url:
                raise CheckFailed("--columns needs APP_CHECK_DATABASE_URL")
            app.cache["columns"] = database.columns(url)
        found_scripts = scripts.classify(root, rules)
        findings = checks.run_all(app, rules, standard, found_scripts)
        if args.run_export_test:
            app.cache["export_test"] = checks.export_test(app, rules, args.python)
        jobs = checks.jobs(app, rules)
        old_lines = checks.old_lines(app, rules)
        columns = checks.own_columns(app, rules)
        apart = checks.scripts_that_write(app)
        makers = numbers.read(app, rules["numbers"])[0]
        number_columns = numbers.number_columns(app, rules["numbers"])
        stated = numbers.declared_by_kind(app, rules["numbers"])
        unread = checks.routes(app)[1]
        if args.import_routes:
            table_of_routes = imported.read_routes(
                root, args.import_routes, args.python
            )
            sign_in = re.compile(rules["start"]["sign_in_paths"])
            replaced = ("start-up:route-owned-twice:", "start-up:own-sign-in:")
            merged = {f.id: f for f in findings if not f.id.startswith(replaced)}
            for found in imported.route_findings(table_of_routes, sign_in):
                merged[found.id] = found
            findings, unread = sorted(merged.values()), 0
    if args.database:
        urls = [
            os.environ.get(name)
            for name in ("APP_CHECK_DATABASE_URL", "APP_CHECK_STARTER_DATABASE_URL")
        ]
        if not all(urls):
            raise CheckFailed("--database needs both database URLs in the environment")
        app_db, starter_db = (
            database.snapshot(url, standard["logins"]) for url in urls if url
        )
        findings = sorted(
            {
                f.id: f
                for f in (
                    *findings,
                    *database.differences(app_db, starter_db, set(standard["tables"])),
                )
            }.values()
        )

    path = args.baseline or args.app / "app-check-baseline.json"
    recorded = known.load(path)
    mode = "imported" if args.import_routes else "source"
    if recorded is not None and recorded.routes != mode:
        raise CheckFailed(
            f"{path} was recorded with routes read from {recorded.routes}"
        )
    if args.record:
        if recorded is not None:
            raise CheckFailed(f"{path} exists; it may only get shorter (--shrink)")
        recorded = known.record(findings, mode)
        known.save(path, recorded)
    elif args.record_check:
        if recorded is None:
            raise CheckFailed(f"no baseline at {path}")
        recorded = known.record_check(findings, recorded, args.record_check)
        known.save(path, recorded)
    elif args.shrink:
        if recorded is None:
            raise CheckFailed(f"no baseline at {path}")
        recorded = known.shrink(findings, recorded)
        known.save(path, recorded)
    verdict = known.compare(findings, recorded or known.Baseline())
    grew: list[str] = []
    if args.against:
        previous = known.load(args.against)
        if previous is None:
            raise CheckFailed(f"no baseline at {args.against}")
        grew = known.grown(recorded or known.Baseline(), previous)

    print(table(jobs, findings, old_lines))
    print()
    print(script_table(found_scripts, rules))
    print()
    print(
        "Number columns: "
        + (
            "not read (--columns)"
            if number_columns is None
            else f"{len(number_columns)}"
        )
        + f". Declared: {stated or 'none'}."
    )
    print(f"Lines that may make a number (a help list, not proof): {len(makers)}.")
    print(
        f"Files that give the export gate their own columns (not counted): "
        f"{len(columns)}, {sum(map(len, columns.values()))} places."
    )
    print(f"Scripts that write files (left to the script rule): {len(apart)}.")
    for path in apart:
        print(f"  {path}")
    if not args.import_routes:
        print(f"Handlers whose mounting could not be read (not compared): {unread}.")
    print()
    print(
        f"Differences: {len(findings)}. New: {len(verdict.new)}. "
        f"Recorded but gone or smaller: {len(verdict.stale)}. "
        f"Added to the list: {len(grew)}."
    )
    shown = verdict.new[:20] if recorded else []
    shown += [f for f in verdict.new if f.id in known.ALWAYS and f not in shown]
    for item in shown:
        print(f"  new  {item.id} {item.detail}".rstrip())
    for key in [*verdict.stale[:20], *grew[:20]]:
        print(f"  list {key}")
    if args.json:
        report = {
            "unread_routes": unread,
            "jobs": [asdict(j) | {"moved": j.moved, "estimate": True} for j in jobs],
            "scripts": [
                {
                    "path": s.path,
                    "kind": s.kind,
                    "evidence": s.evidence,
                    "declared": s.declared,
                }
                for s in found_scripts
            ],
            "differences": [
                asdict(f) | {"id": f.id, "estimate": f.rule in ESTIMATES}
                for f in findings
            ],
            "own_export_columns": columns,
            "scripts_that_write": apart,
            "number_columns": number_columns,
            "maker_lines": [
                {"where": m.subject, "sign": m.sign, "line": m.line} for m in makers
            ],
            "new": [f.id for f in verdict.new],
            "stale": verdict.stale,
            "grew": grew,
        }
        args.json.write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    return 0 if verdict.ok and not grew else 1


def main(argv: list[str] | None = None) -> int:
    try:
        return run(_parser().parse_args(argv))
    except CheckFailed as error:
        print(f"the check could not run: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
