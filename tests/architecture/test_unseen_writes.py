"""The list of writes the write rules can't see (`scripts/unseen_writes.py`)."""

from __future__ import annotations

from pathlib import Path

from scripts.unseen_writes import new_since, unseen

_MODELS = """
class Seen:
    __tablename__ = "seen"
    __kind__ = kind()

class Bare:
    __tablename__ = "bare"
"""

_WRITES = """
from sqlalchemy import delete, insert, text, update
from .models import Bare, Seen

def f(db, conn):
    db.execute(update(Seen))
    db.execute(delete(Seen))
    db.execute(insert(Seen))
    db.execute(Seen.__table__.delete())
    conn.execute(update(Bare))
    db.execute(text("DELETE FROM public.bare WHERE id = 1"))
    [].insert(0, Seen)
"""


def _plant(root: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        path = root / "packages/dotmac-a/src/dotmac_a" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    (root / "app").mkdir(exist_ok=True)


def test_what_the_hooks_see_is_not_listed_and_the_rest_is(tmp_path: Path) -> None:
    _plant(tmp_path, {"models.py": _MODELS, "work.py": _WRITES})
    writes, bare = unseen(tmp_path)
    assert [(w.how, w.table, w.declared) for w in writes] == [
        ("insert", "seen", True),
        ("delete", "seen", True),
        ("update", "bare", False),
        ("sql delete", "bare", False),
    ]
    assert [(owner, table) for owner, table, _ in bare] == [("a", "bare")]


def test_only_what_the_base_had_not_is_new(tmp_path: Path) -> None:
    _plant(tmp_path, {"models.py": _MODELS, "work.py": _WRITES})
    now = unseen(tmp_path)
    assert new_since(now, now) == ([], [])
    assert new_since(([], []), now) == now
