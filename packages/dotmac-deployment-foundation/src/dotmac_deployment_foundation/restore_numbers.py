"""``restore.numbers.json``: the highest document numbers a restore is about to lose.

Written by every restore attempt into the app's key folder, beside
``restore.mark``, and read by the app's `dotmac-app-key pause`. ``read_for`` is
the tag of the ONE database a restore put back, when it read every counter of
the database it replaced; else empty. No other database takes those numbers as
all there were, or a later restore by hand would trust old ones. The file never
goes down: the highest number of a series wins.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from .errors import StepFailed

NUMBERS_FILE: Final = "restore.numbers.json"
_FORMAT: Final = "dotmac-restore-numbers/1"
#: The counters of dotmac-numbering, and whether a row is a company's.
_TABLES: Final = (
    ("mod_numbering.series_counters", "tenant_id::text"),
    ("mod_numbering.platform_series_counters", "NULL"),
)


#: The kernel's own number of a database (``app_keys.database_mark``).
_NUMBER: Final = (
    "SELECT s.system_identifier::text || ':' || d.oid::text || ':' || "
    "to_regclass('public.app_key_checks')::oid::text "
    "FROM pg_control_system() s, pg_database d WHERE d.datname = current_database()"
)


def database_tag(ask: Callable[[str], str]) -> str:
    """ "": no key table there, so nobody can be told apart."""
    number = ask(_NUMBER).strip()
    return hashlib.sha256(number.encode()).hexdigest()[:16] if number else ""


def read_counters(ask: Callable[[str], str]) -> list[dict[str, Any]] | None:
    """The highest number given in every series; None: no counters table here.

    ``ask`` runs one statement on that database and returns what psql said."""
    found: list[dict[str, Any]] | None = None
    for table, company in _TABLES:
        if ask(f"SELECT to_regclass('{table}') IS NOT NULL").strip() != "t":
            continue
        said = ask(
            # a row the row rules hide is an error, never "not there"
            "SET row_security = off; "  # noqa: S608  # nosec B608
            "SELECT coalesce(jsonb_agg(jsonb_build_object("
            f"'tenant', {company}, 'series', series_code, 'period', period_key, "
            f"'last', next_value - 1)), '[]') FROM {table} WHERE next_value > 1"
        )
        found = [*(found or []), *json.loads(said)]
    return found


def came_from_unread(ask: Callable[[str], str]) -> bool:
    """The database being replaced was itself put back without its numbers."""
    if ask("SELECT to_regclass('public.app_restores') IS NOT NULL").strip() != "t":
        return False
    return (
        ask(
            "SELECT coalesce((SELECT (numbers->>'read') IS DISTINCT FROM 'true' "
            "FROM public.app_restores ORDER BY restored_until DESC, mark DESC "
            "LIMIT 1), false)"
        ).strip()
        == "t"
    )


def _document(path: Path) -> dict[str, Any]:
    """The file as it stands; a missing or unreadable one is empty, as the app
    takes it."""
    empty: dict[str, Any] = {"format": _FORMAT, "restores": [], "series": []}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document["format"] != _FORMAT:
            return empty
        list(document["restores"])
        document["series"] = _highest(document["series"], ())
    except FileNotFoundError:
        return empty
    except (ValueError, KeyError, TypeError, AttributeError):
        return empty
    return dict(document)


def _highest(
    kept: Sequence[Mapping[str, Any]], more: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    found: dict[tuple[Any, str, str], int] = {}
    for row in (*kept, *more):
        key = (row.get("tenant"), str(row["series"]), str(row["period"]))
        found[key] = max(found.get(key, 0), int(row["last"]))
    return [
        {"tenant": tenant, "series": series, "period": period, "last": last}
        for (tenant, series, period), last in found.items()
    ]


def write_restore_numbers(
    key_dir: Path, series: Sequence[Mapping[str, Any]], *, read_for: str
) -> bool:
    """False when the app has no key folder there. A file that cannot be written
    stops the restore: an old ``read_for`` may be left in it."""
    folder = key_dir / "web"
    if not folder.is_dir():
        return False
    path = folder / NUMBERS_FILE
    part = folder / f"{NUMBERS_FILE}.part"
    try:
        document = _document(path)
        document.update(read_for=read_for, series=_highest(document["series"], series))
        part.unlink(missing_ok=True)
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            # it says how much a company invoices: the web group, not everyone
            keys = folder / "web.keys"
            if keys.is_file() and keys.stat().st_mode & 0o040:
                os.fchown(handle.fileno(), -1, keys.stat().st_gid)
                os.fchmod(handle.fileno(), 0o640)
            handle.write(json.dumps(document))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, path)
    except OSError:
        raise StepFailed(
            "restore", f"the numbers file could not be written in {folder}"
        ) from None
    return True


__all__ = [
    "NUMBERS_FILE",
    "came_from_unread",
    "database_tag",
    "read_counters",
    "write_restore_numbers",
]
