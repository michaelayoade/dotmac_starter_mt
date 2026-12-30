"""What a migration run applies, and what a released revision waits for.

A separate module from `configuration`, which may import nothing that could
reach a database runtime.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dotmac_kernel.monitoring.redaction import declare_constants


def report_revisions() -> Callable[..., None]:
    """For `context.configure(on_version_apply=...)`: log each revision applied.
    A revision id is a constant of the code, so it is declared and shown."""
    logger = logging.getLogger("dotmac.migrations")

    def applied(*, step: Any, **_: object) -> None:
        declare_constants(step.up_revision_ids)
        for revision in step.up_revision_ids:
            if step.is_upgrade:
                logger.info("upgraded to revision %s", revision)
            else:
                logger.info("downgraded from revision %s", revision)

    return applied


def revision_dependencies(scripts: Any) -> dict[str, tuple[str, ...]]:
    """What each revision of an Alembic ``ScriptDirectory`` waits for in another
    lineage: its resolved ``depends_on``, sorted. Revisions without one are left
    out. Install the assembly's bindings and planes before building ``scripts``.
    """
    found = {}
    for script in scripts.walk_revisions():
        given = script.dependencies or ()
        given = (given,) if isinstance(given, str) else given
        if given:
            found[script.revision] = tuple(sorted(set(given)))
    return dict(sorted(found.items()))


def moved_dependencies(
    scripts: Any, recorded: Mapping[str, Sequence[str]]
) -> list[str]:
    """Where a revision no longer waits for what the record says.

    Alembic counts everything a recorded revision waits for as applied. So when
    the binding of a revision that databases already hold moves to a newer
    provider revision, those databases skip every provider revision up to it
    without a word, or stop with "overlaps with other requested revisions".
    """
    now = revision_dependencies(scripts)
    composed = {script.revision for script in scripts.walk_revisions()}
    problems = []
    for revision, before in recorded.items():
        given = now.get(revision, ())
        if revision not in composed:
            problems.append(f"{revision}: recorded, but not composed here")
        elif given != tuple(sorted(set(before))):
            problems.append(
                f"{revision}: waited for {', '.join(sorted(before)) or 'nothing'}, "
                f"now for {', '.join(given) or 'nothing'}. Put the binding back; "
                "a new need gets a new prerequisite name and a new revision"
            )
    problems += [
        f"{revision}: waits for {', '.join(given)} and is not in the record"
        for revision, given in now.items()
        if revision not in recorded
    ]
    return sorted(problems)


__all__ = [
    "moved_dependencies",
    "report_revisions",
    "revision_dependencies",
]
