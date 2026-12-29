"""Is there a recent, whole copy at the second place, and is it proved?

Two proofs, neither standing in for the other: `local-proof`, a rehearsal of a
local run, which needs no key (`restore_proof_max_age_days`, default 30); and
`offsite-proof`, a copy fetched and opened with the owner's key
(`offsite_proof_max_age_days`, default 90).

Run by its own timer, not by the backup job, so a job that never ran is noticed.
It needs the descriptor and a login at the second place, so it can run on
another machine. Ages come from the second place's own clock.

It writes a metrics file for the existing monitoring, the alarm rules that go
with it (bad, stale or missing) and a status file for the app's own health
route::

    register_check("backup", lambda: backup_is_well(STATUS_FILE))
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Any, Final

from . import dataset_backup as capture
from .backup_offsite import LAST_ATTEMPT, Offsite, _order_ended
from .backup_receiver import order_has_ended
from .errors import DeploymentFoundationError
from .spec import BackupDataset

__all__ = [
    "DatasetHealth",
    "alert_rules",
    "assess",
    "backup_is_well",
    "report_attempt",
    "write_alert_rules",
    "write_reports",
]

STATUS_SCHEMA: Final = "dotmac.foundation.backup-health.v1"
REHEARSAL_SUFFIX: Final = ".rehearsal.json"
_DAY: Final = 86400
ATTEMPT_SUFFIX: Final = ".attempt.json"
#: How often the checker is run unless said otherwise. A check is overdue after
#: two intervals: the alarm, the app's own check and its health page all take
#: that one figure.
CHECK_INTERVAL_SECONDS: Final = 3600
_CLOCK_TOLERANCE_SECONDS: Final = 300
#: Room a single run asks for, as a multiple of the newest one.
_ROOM: Final = 3
#: Good nights the space alarm leaves, when nothing old is removed any more.
WARN_NIGHTS: Final = 7
_SPACE: Final = ("source-space-low", "far-space-low")


@dataclass(frozen=True, slots=True)
class DatasetHealth:
    dataset: str
    problems: tuple[str, ...]
    age_seconds: int | None = None
    local_proof_age_seconds: int | None = None
    offsite_proof_age_seconds: int | None = None
    far_free_bytes: int | None = None
    source_free_bytes: int | None = None
    #: Days until the standing order of the last backup runs out.
    order_days_left: int | None = None
    #: Size of the newest run, and what the last backup keeps free besides.
    newest_bytes: int = 0
    reserve_bytes: int = 0
    wanted_bytes: int = 0
    #: The shared backup's sentence on files, and whether the newest run has
    #: files that no backup of ours holds.
    files: str = ""
    files_unbacked: bool = False


def with_space(
    results: list[DatasetHealth], *, warn_nights: int = WARN_NIGHTS
) -> list[DatasetHealth]:
    """The space alarms, over all datasets given: they are taken to share the
    disk here and the product's room at the second place. Each night may add
    one run of every one, and a run refuses below the reserve and twice its own
    size; the alarm leaves `warn_nights` good nights."""
    total = sum(r.newest_bytes for r in results)
    largest = max((r.newest_bytes for r in results), default=0)
    room = (warn_nights + 1) * total
    found = []
    for r in results:
        problems = [p for p in r.problems if p not in _SPACE]
        here = max(r.wanted_bytes, r.reserve_bytes + room + largest)
        if r.source_free_bytes is not None and r.source_free_bytes < here:
            problems.append("source-space-low")
        if r.far_free_bytes is not None and r.far_free_bytes < room:
            problems.append("far-space-low")
        found.append(replace(r, problems=tuple(problems)))
    return found


def _local_runs(folder: Path) -> list[tuple[str, float]]:
    return [
        (
            path.name.removesuffix(capture.MANIFEST_SUFFIX),
            float(run["created_at_epoch"]),
        )
        for path, run in capture.manifests(folder)
    ]


def _dated_ahead(made: list[tuple[str, float]], now: float) -> list[str]:
    """Each run dated ahead of the clock, by name. Such a date can pass for a
    passed order end, which stops every clean-up; nothing is removed for it."""
    late = now + capture.CLOCK_SKEW_SECONDS
    return sorted({f"run-dated-ahead:{name}" for name, at in made if at > late})


def local_health(
    code: str, folder: Path | None, clock: Callable[[], float] = time.time
) -> DatasetHealth:
    """A dataset without a second place: not well, and what can still be seen
    here, the order and the room."""
    problems = ["no-second-place"]
    if folder is None or not folder.is_dir():
        return DatasetHealth(code, tuple(problems))
    if _order_ended(folder, None, clock()):
        problems.append("order-ended")
    runs = capture.manifests(folder)
    problems.extend(_dated_ahead(_local_runs(folder), clock()))
    if runs:
        problems.extend(f"held:{hold}" for hold in runs[-1][1]["holds"])
    try:
        record = json.loads((folder / LAST_ATTEMPT).read_bytes())
        reserve = int(record.get("reserve_bytes", 0))
        wanted = int(record.get("wanted_bytes", 0))
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        reserve = wanted = 0
    return DatasetHealth(
        code,
        tuple(problems),
        source_free_bytes=shutil.disk_usage(folder).free,
        newest_bytes=sum(a["bytes"] for a in runs[-1][1]["artifacts"]) if runs else 0,
        reserve_bytes=reserve,
        wanted_bytes=wanted,
    )


def report_attempt(
    folder: Path,
    offsite: Offsite | None,
    *,
    outcome: str,
    step: str = "",
    leftovers: int = 0,
    order_not_after: int | None = None,
    reserve_bytes: int = 0,
    clock: Callable[[], float] = time.time,
) -> None:
    """Say how a run went, success or not, so that a run failing every night is
    seen and not only one that never arrives. Never raises: it must not replace
    the error it is reporting, and silence is caught by lateness."""
    with suppress(OSError, DeploymentFoundationError):
        capture._private_folders(folder)
        runs = capture.manifests(folder)
        last = sum(a["bytes"] for a in runs[-1][1]["artifacts"]) if runs else 0
        now = int(clock())
        record = {
            "outcome": outcome,
            "step": step,
            "at_epoch": now,
            "leftovers": leftovers,
            "free_bytes": shutil.disk_usage(folder).free,
            # The reserve too: below it a run refuses before it starts.
            "wanted_bytes": reserve_bytes + _ROOM * last,
            "reserve_bytes": reserve_bytes,
        }
        if proof := _local_proof(folder):
            record["local_proof"] = proof
        if order_not_after is not None:
            record["order_not_after"] = order_not_after
            made = [float(run["created_at_epoch"]) for _, run in runs]
            if order_has_ended(order_not_after, now, made):
                record["order_ended"] = True
        # Whole or not at all: the clean-up of a deploy reads this record.
        path = folder / LAST_ATTEMPT
        part = folder / f"{LAST_ATTEMPT}.part"
        part.unlink(missing_ok=True)
        with capture._private_file(part) as handle:
            handle.write(json.dumps(record).encode())
        os.replace(part, path)
        if offsite is not None:
            name = f"{record['at_epoch']}-{uuid.uuid4().hex[:8]}{ATTEMPT_SUFFIX}"
            with tempfile.TemporaryFile() as log:
                offsite.put(path, name, log)


def order_ended(folder: Path, clock: Callable[[], float] = time.time) -> bool:
    """For a dataset without a second place: what the last run here recorded."""
    return _order_ended(folder, None, clock())


def _local_proof(folder: Path) -> dict[str, Any] | None:
    """The newest rehearsal of a local run: which, when and how it went."""
    newest: dict[str, Any] | None = None
    for path in folder.glob(f"*{REHEARSAL_SUFFIX}"):
        try:
            found = json.loads(path.read_text("utf-8"))
            facts = {
                "run": str(found["run"]),
                "outcome": str(found["outcome"]),
                "at_epoch": int(found["at_epoch"]),
            }
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
        if newest is None or facts["at_epoch"] > newest["at_epoch"]:
            newest = facts
    return newest


def _proof(name: str, outcome: str, age: int, days: int, problems: list[str]) -> None:
    if age < -capture.CLOCK_SKEW_SECONDS:
        problems.append(f"{name}:future-dated")
    elif outcome != "restorable":
        problems.append(f"{name}:{outcome}")
    elif age > days * _DAY:
        problems.append(f"{name}:late")


def assess(
    dataset: BackupDataset,
    offsite: Offsite,
    log: IO[bytes],
    *,
    folder: Path | None = None,
    max_clock_skew_seconds: int = 300,
    clock: Callable[[], float] = time.time,
) -> DatasetHealth:
    try:
        found = _assess(dataset, offsite, log, folder, max_clock_skew_seconds, clock)
        return with_space([found])[0]
    except (
        DeploymentFoundationError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
    ):
        return DatasetHealth(dataset.code, ("unreadable",))


def _assess(
    dataset: BackupDataset,
    offsite: Offsite,
    log: IO[bytes],
    folder: Path | None,
    max_skew: int,
    clock: Callable[[], float],
) -> DatasetHealth:
    now, files, far_free = offsite.survey(log)
    problems = []
    if abs(now - clock()) > max_skew:
        problems.append("clocks-differ")
    attempts = sorted(
        (name for name in files if name.endswith(ATTEMPT_SUFFIX)),
        key=lambda name: (files[name]["received"], name),
    )
    source_free = None
    noted = None
    order_left = None
    reserve = wanted = 0
    if attempts:
        attempt = files[attempts[-1]]["record"]
        source_free = int(attempt["free_bytes"])
        noted = attempt.get("local_proof")
        if attempt["outcome"] == "failed":
            problems.append(f"last-run-failed:{attempt['step']}")
        if attempt["leftovers"]:
            problems.append("rehearsal-left-a-copy")
        reserve = int(attempt.get("reserve_bytes", 0))
        wanted = int(attempt["wanted_bytes"])
        if (ends := attempt.get("order_not_after")) is not None:
            made = [
                float(found["record"]["created_at_epoch"])
                for name, found in files.items()
                if name.endswith(capture.MANIFEST_SUFFIX) and found["record"]
            ]
            order_left = int((int(ends) - max([now, *made])) // _DAY)
            if order_has_ended(int(ends), now, made):
                problems.append("order-ended")
    made_far = [
        (
            name.removesuffix(capture.MANIFEST_SUFFIX),
            float(found["record"]["created_at_epoch"]),
        )
        for name, found in files.items()
        if name.endswith(capture.MANIFEST_SUFFIX) and found["record"]
    ]
    made_here = _local_runs(folder) if folder and folder.is_dir() else []
    problems.extend(_dated_ahead(made_far + made_here, now))
    # On the database's own server the records are read where they are written;
    # elsewhere, what the last nightly run said.
    here = _local_proof(folder) if folder else None
    local = max(filter(None, (noted, here)), key=lambda p: p["at_epoch"], default=None)
    local_age = None
    if local is None:
        problems.append("local-proof:missing")
    else:
        local_age = int(now - local["at_epoch"])
        _proof(
            "local-proof",
            local["outcome"],
            local_age,
            dataset.restore_proof_max_age_days,
            problems,
        )
    runs = sorted(
        (name for name in files if name.endswith(capture.MANIFEST_SUFFIX)),
        key=lambda name: (files[name]["received"], name),
    )
    if not runs:
        return DatasetHealth(
            dataset.code,
            (*problems, "missing", "offsite-proof:missing"),
            local_proof_age_seconds=local_age,
            far_free_bytes=far_free,
            source_free_bytes=source_free,
            order_days_left=order_left,
            reserve_bytes=reserve,
            wanted_bytes=wanted,
        )
    newest = files[runs[-1]]["record"]
    if newest["created_at_epoch"] > now + capture.CLOCK_SKEW_SECONDS:
        problems.append("future-dated")
    age = int(now - files[runs[-1]]["received"])
    # A nightly run is never exactly a day apart: allow a quarter more.
    interval = dataset.expected_backup_interval_seconds
    if age > interval + max(3600, interval // 4):
        problems.append("late")
    if any(
        files.get(a["file"], {}).get("bytes") != a["bytes"] for a in newest["artifacts"]
    ):
        problems.append("damaged")
    problems.extend(f"held:{hold}" for hold in newest["holds"])
    kept = newest.get("kept_databases", {})
    if kept and dataset.server is not None:
        oldest = newest["created_at_epoch"] - dataset.server.kept_days * _DAY
        if len(kept) > dataset.server.kept_max or any(
            0 < at < oldest for at in kept.values()
        ):
            problems.append("kept-databases-over-limit")
    if len(runs) > 1 and dataset.server is not None:
        before = files[runs[-2]]["record"]
        floor = _dump_bytes(before) * (100 - dataset.server.shrink_percent) / 100
        if _dump_bytes(newest) < floor:
            problems.append("too-small")
    opened = sorted(
        (name for name in files if name.endswith(REHEARSAL_SUFFIX)),
        key=lambda name: (files[name]["received"], name),
    )
    opened_age = None
    if not opened:
        problems.append("offsite-proof:missing")
    else:
        opened_age = int(now - files[opened[-1]]["received"])
        record = files[opened[-1]]["record"]
        # The proof is of particular files, not of the dataset in general.
        rehearsed_run = f"{record['run']}{capture.MANIFEST_SUFFIX}"
        if (
            rehearsed_run not in files
            or files[rehearsed_run]["record"]["sha256"] != record["manifest_sha256"]
        ):
            problems.append("offsite-proof:other-files")
        else:
            _proof(
                "offsite-proof",
                record["outcome"],
                opened_age,
                dataset.offsite_proof_days,
                problems,
            )
    return DatasetHealth(
        dataset.code,
        tuple(problems),
        age,
        local_age,
        opened_age,
        far_free,
        source_free,
        order_left,
        sum(a["bytes"] for a in newest["artifacts"]),
        reserve,
        wanted,
    )


def _dump_bytes(manifest: dict[str, Any]) -> int:
    return int(next(a["bytes"] for a in manifest["artifacts"] if a["role"] == "dump"))


def _replace(path: Path, text: str) -> None:
    part = path.with_name(f".{path.name}.part")
    part.unlink(missing_ok=True)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
        os.fchmod(handle.fileno(), 0o644)
    os.replace(part, path)


def write_reports(
    results: list[DatasetHealth],
    *,
    product: str,
    environment: str,
    status_file: Path,
    metrics_file: Path | None = None,
    clock: Callable[[], float] = time.time,
    check_interval_seconds: int = CHECK_INTERVAL_SECONDS,
) -> None:
    """No secrets and no paths in either file; both are readable by others."""
    now = int(clock())
    _replace(
        status_file,
        json.dumps(
            {
                "schema": STATUS_SCHEMA,
                "checked_at_epoch": now,
                "max_check_age_seconds": 2 * check_interval_seconds,
                "datasets": {r.dataset: list(r.problems) for r in results},
                # Of the newest copy at the second place; unknown ones left out.
                "ages": {
                    r.dataset: r.age_seconds
                    for r in results
                    if r.age_seconds is not None
                },
                **(
                    {
                        "files": {
                            r.dataset: {"said": r.files, "outside": r.files_unbacked}
                            for r in results
                            if r.files
                        }
                    }
                    if any(r.files for r in results)
                    else {}
                ),
            }
        ),
    )
    if metrics_file is None:
        return
    lines = []
    for result in results:
        labels = (
            f'{{product="{product}",environment="{environment}",'
            f'dataset="{result.dataset}"}}'
        )
        lines.append(f"dotmac_backup_ok{labels} {int(not result.problems)}")
        # One figure per problem, so that one never hides another.
        for problem in result.problems:
            named = problem.replace("\\", "\\\\").replace('"', '\\"')
            named = named.replace("\n", " ")
            lines.append(f'dotmac_backup_problem{labels[:-1]},problem="{named}"}} 1')
        lines.append(f"dotmac_backup_checked_timestamp_seconds{labels} {now}")
        # An unknown age is left out, never written as zero.
        if result.age_seconds is not None:
            lines.append(f"dotmac_backup_age_seconds{labels} {result.age_seconds}")
        for name, value in (
            ("far_free_bytes", result.far_free_bytes),
            ("source_free_bytes", result.source_free_bytes),
            ("order_days_left", result.order_days_left),
        ):
            if value is not None:
                lines.append(f"dotmac_backup_{name}{labels} {value}")
        for name, value in (
            ("local_proof_age_seconds", result.local_proof_age_seconds),
            ("offsite_proof_age_seconds", result.offsite_proof_age_seconds),
        ):
            if value is not None:
                lines.append(f"dotmac_backup_{name}{labels} {value}")
    _replace(metrics_file, "\n".join(lines) + "\n")


def alert_rules(
    *,
    product: str,
    environment: str,
    datasets: list[str],
    check_interval_seconds: int = CHECK_INTERVAL_SECONDS,
) -> str:
    """The alarms that go with the metrics file, to load into the monitoring.

    A check that has stopped leaves its last good figures behind, so silence is
    its own alarm: too old, or not there at all.
    """
    lines = [
        "groups:",
        f"  - name: dotmac_backup_{product}_{environment}",
        "    rules:",
    ]
    for dataset in datasets:
        of = f'{{product="{product}",environment="{environment}",dataset="{dataset}"}}'
        silent = (
            f"time() - dotmac_backup_checked_timestamp_seconds{of} > "
            f"{2 * check_interval_seconds} "
            f"or absent(dotmac_backup_checked_timestamp_seconds{of})"
        )
        for name, expression, wait in (
            ("DotmacBackupNotWell", f"dotmac_backup_ok{of} == 0", "15m"),
            ("DotmacBackupCheckSilent", silent, "15m"),
            ("DotmacBackupProblem", f"dotmac_backup_problem{of} == 1", "15m"),
        ):
            lines += [
                f"      - alert: {name}",
                f"        expr: {json.dumps(expression)}",
                f"        for: {wait}",
                "        labels:",
                "          severity: page",
                f"          product: {product}",
                f"          dataset: {dataset}",
            ]
        # A warning of its own: a backup with 30 days of order left is well.
        lines += [
            "      - alert: DotmacBackupOrderRunningOut",
            f"        expr: {json.dumps(f'dotmac_backup_order_days_left{of} <= 30')}",
            "        for: 1h",
            "        labels:",
            "          severity: warning",
            f"          product: {product}",
            f"          dataset: {dataset}",
        ]
    return "\n".join(lines) + "\n"


def write_alert_rules(path: Path, **options: Any) -> None:
    _replace(path, alert_rules(**options))


def backup_is_well(
    status_file: Path,
    *,
    clock: Callable[[], float] = time.time,
) -> bool:
    """For `register_check`: false when unwell, when the checker itself has gone
    quiet, or when there is nothing to read."""
    try:
        status = json.loads(Path(status_file).read_text("utf-8"))
        limit = status.get("max_check_age_seconds", 2 * CHECK_INTERVAL_SECONDS)
        age = clock() - status["checked_at_epoch"]
        datasets = status["datasets"]
        return (
            status["schema"] == STATUS_SCHEMA
            and -_CLOCK_TOLERANCE_SECONDS <= age <= limit
            and bool(datasets)
            and not any(datasets.values())
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
