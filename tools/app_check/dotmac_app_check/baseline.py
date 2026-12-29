"""The known differences: a list that may only get shorter."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from dotmac_app_check.checks import Finding
from dotmac_app_check.source import CheckFailed

#: The checks that existed before a list named the checks it covers.
FIRST_CHECKS = (
    "database",
    "exceptions",
    "modules",
    "screens",
    "settings",
    "start-up",
    "versions",
)
ALL_CHECKS = (*FIRST_CHECKS, "scripts", "health", "alerts", "numbers")
#: Differences that are never recorded or excused: they always fail.
NEVER_RECORDED = frozenset({"expired", "declaration-stale", "bad-set-list"})


@dataclass
class Baseline:
    recorded: dict[str, int] = field(default_factory=dict)
    excused: dict[str, dict[str, str]] = field(default_factory=dict)
    #: How routes were read; the two ways do not compare.
    routes: str = "source"
    checks: tuple[str, ...] = FIRST_CHECKS


#: Never recorded and never excused: each leaves the app looking well when it is not.
ALWAYS = frozenset(
    {
        "health:no-table-check:application",
        "start-up:inbox-contract-missing:application",
        "start-up:inbox-channels-not-bound:application",
        "start-up:inbox-link-kind-missing:application",
    }
)


def _seal(recorded: dict[str, int], checks: tuple[str, ...]) -> str:
    # A list from before checks were named keeps the seal it was written with.
    sealed = recorded if checks == FIRST_CHECKS else [recorded, list(checks)]
    text = json.dumps(sealed, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def load(path: Path) -> Baseline | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        recorded = dict(data["recorded"])
        excused = {entry["id"]: entry for entry in data.get("excused", [])}
        seal = data["seal"]
        routes = data.get("routes", "source")
        checks = tuple(data.get("checks", FIRST_CHECKS))
    except (ValueError, KeyError, TypeError) as error:
        raise CheckFailed(f"{path} is not a baseline: {error!r}") from error
    if seal != _seal(recorded, checks):
        raise CheckFailed(
            f"{path}: the recorded list was edited by hand; only `excused` may be, "
            "with a reason and an owner"
        )
    for key, entry in excused.items():
        if not all(str(entry.get(k, "")).strip() for k in ("reason", "owner")):
            raise CheckFailed(f"{path}: {key} is excused without a reason and owner")
    return Baseline(recorded, excused, routes, checks)


def save(path: Path, baseline: Baseline) -> None:
    data = {
        "recorded": dict(sorted(baseline.recorded.items())),
        "routes": baseline.routes,
        "checks": list(baseline.checks),
        "seal": _seal(baseline.recorded, baseline.checks),
        "excused": [baseline.excused[k] for k in sorted(baseline.excused)],
    }
    path.write_text(json.dumps(data, indent=2) + "\n", "utf-8")


@dataclass(frozen=True)
class Verdict:
    new: list[Finding]
    #: Recorded entries that are gone or smaller than recorded.
    stale: list[str]

    @property
    def ok(self) -> bool:
        return not self.new and not self.stale


def _recordable(finding: Finding) -> bool:
    return finding.rule not in NEVER_RECORDED and finding.id not in ALWAYS


def record(findings: list[Finding], routes: str) -> Baseline:
    return Baseline(
        {f.id: f.count for f in findings if _recordable(f)},
        routes=routes,
        checks=ALL_CHECKS,
    )


def record_check(findings: list[Finding], baseline: Baseline, check: str) -> Baseline:
    """Add the differences of a check newer than the list. Only ever once."""
    if check not in ALL_CHECKS:
        raise CheckFailed(f"no check {check!r}")
    if check in baseline.checks:
        raise CheckFailed(f"{check!r} is already in the list; it may only get shorter")
    added = {f.id: f.count for f in findings if f.check == check and _recordable(f)}
    return Baseline(
        baseline.recorded | added,
        baseline.excused,
        baseline.routes,
        (*baseline.checks, check),
    )


def compare(findings: list[Finding], baseline: Baseline) -> Verdict:
    now = {f.id: f.count for f in findings}
    new = [
        f
        for f in findings
        if not _recordable(f)
        or (f.id not in baseline.excused and f.count > baseline.recorded.get(f.id, 0))
    ]
    stale = sorted(
        key for key, count in baseline.recorded.items() if now.get(key, 0) < count
    ) + sorted(key for key in baseline.excused if key not in now)
    return Verdict(new, stale)


def shrink(findings: list[Finding], baseline: Baseline) -> Baseline:
    """Drop what has gone and lower what shrank. Never adds or raises."""
    now = {f.id: f.count for f in findings}
    return Baseline(
        {
            key: min(count, now[key])
            for key, count in baseline.recorded.items()
            if key in now
        },
        {key: e for key, e in baseline.excused.items() if key in now},
        baseline.routes,
        baseline.checks,
    )


def grown(current: Baseline, previous: Baseline) -> list[str]:
    # A check the earlier list did not cover yet is its first recording.
    return sorted(
        key
        for key, count in current.recorded.items()
        if key.split(":", 1)[0] in previous.checks
        and count > previous.recorded.get(key, 0)
    )
