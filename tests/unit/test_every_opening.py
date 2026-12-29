"""Every record action of every app is pressed, and every opening is asked.

With a made-up id, on a session that holds nothing: the record isn't there, so
the product refuses in its own words. Anything else (``TypeError``,
``AttributeError``, ``KeyError``, ``ListSpecError``) is a button that fails on
every record: an id of the wrong type (D-1907), an opening that leaves a
question out (D-1953, D-1954). Nothing is written per module and no database is
needed.

An opening that refuses a missing record isn't asked further;
``scripts/openings.py`` reads those.

Each app is loaded in a process of its own, as the checks under ``scripts/``
load it: this file is also what that process runs.
"""

from __future__ import annotations

import gc
import json
import os
import secrets
import subprocess
import sys
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
_MARK = "EVERY-OPENING "


@pytest.mark.parametrize(
    "app", ["app.main", "app.example.main", "example_control.main"]
)
def test_every_button_and_opening_reaches_the_product(app: str) -> None:
    paths = [ROOT, ROOT / "scripts", *sorted((ROOT / "packages").glob("*/src"))]
    env = {
        "HOME": os.environ.get("HOME", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join(str(p) for p in paths),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        "DATABASE_URL": "postgresql+psycopg://x:x@localhost:1/x",
        "SESSION_HASH_SECRET": secrets.token_urlsafe(48),
    }
    done = subprocess.run(  # noqa: S603 - this interpreter, this file
        [sys.executable, str(Path(__file__).resolve()), app],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    line = next((x for x in done.stdout.splitlines() if x.startswith(_MARK)), "")
    assert line, (done.stdout + done.stderr)[-3000:]
    said = json.loads(line[len(_MARK) :])
    assert said["pressed"], "no record action was found"
    assert said["failed"] == []


# -- what runs in the app's own process --------------------------------------


def _nothing() -> MagicMock:
    """A result without a row."""
    from sqlalchemy.exc import NoResultFound

    found = MagicMock()
    found.__iter__.side_effect = lambda: iter(())
    found.all.return_value = []
    for name in ("first", "one_or_none", "scalar", "scalar_one_or_none"):
        getattr(found, name).return_value = None
    for name in ("one", "scalar_one"):
        getattr(found, name).side_effect = NoResultFound
    for name in ("scalars", "mappings", "unique", "tuples"):
        getattr(found, name).return_value = found
    return found


def _context() -> Any:
    from dotmac_kernel.lists import ListContext

    class _MayDoAll(ListContext):
        def can(self, permission: Any) -> bool:
            return True

    db = MagicMock()
    db.info = {}
    db.get.return_value = None
    db.scalar.return_value = None
    db.scalars.return_value = _nothing()
    db.execute.return_value = _nothing()
    person = uuid.uuid4()
    return _MayDoAll(
        db=db,
        tenant_id=uuid.uuid4(),
        actor=SimpleNamespace(id=person),
        actor_id=str(person),
        now=datetime.now(UTC),
        key="pressed",
        audience="staff",
    )


def _made_up(ctx: Any, item: Any, value: str) -> Any:
    """An answer of the question's own type, so the press reaches the command."""
    kind = item.value_type or {"number": "decimal", "date": "date"}.get(item.kind)
    if item.kind == "checkbox":
        return False
    if item.kind == "record":
        return str(uuid.uuid4())
    if kind == "integer":
        return 1
    if kind in ("decimal", "money"):
        return Decimal(1)
    if item.kind == "datetime":
        return ctx.now
    if kind == "date":
        return date(2026, 1, 5)
    if isinstance(item.options, tuple | list) and item.options:
        return str(item.options[0][0])  # a choice the form offers
    return "made up"


def _refusal(fault: Exception) -> bool:
    """The product's own words: a class of the product, never a broken
    declaration."""
    from dotmac_kernel.lists import ListSpecError

    owned = type(fault).__module__.startswith("dotmac_")
    return owned and not isinstance(fault, ListSpecError)


def _press_all(app: str) -> dict[str, Any]:
    from questions_build import _load

    _load(app)
    from dotmac_kernel import record_kind

    record_kind._answer = _made_up
    failed: set[str] = set()
    pressed = 0

    def tried(button: str, call: Any) -> None:
        try:
            call()
        except Exception as fault:  # judged by whose it is
            if not _refusal(fault):
                failed.add(f"{button}: {type(fault).__name__}: {fault}"[:300])

    for item in gc.get_objects():
        if isinstance(item, record_kind._Action):
            said, key = item.said, item.key_type
            if said.spec.get("on") == "list":
                continue
            run, button = item.run, f"{said.label.message_id} ({said.code})"
        elif isinstance(item, record_kind._ChangeForm):
            said, key = item.said, item.key_type
            run, button = None, f"{item.data.code} (change)"
        else:
            continue
        record = str(uuid.uuid4()) if key is uuid.UUID else "1"
        if said.now is not None:
            asked = (said.now, said.ask, _context(), record, key)
            tried(f"{button} now=", partial(record_kind._opening, *asked))
        if run is not None:
            pressed += 1
            tried(button, partial(run, _context(), record, {}, "as seen"))
    return {"pressed": pressed, "failed": sorted(failed)}


if __name__ == "__main__":
    print(_MARK + json.dumps(_press_all(sys.argv[1])))
