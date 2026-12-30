"""No code but `identity_storage` removes a role grant: it writes the history in
the same save. An ORM delete is refused while it runs; statements are found here."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_REMOVES = re.compile(
    r"delete\(\s*(cast\(\s*Table,\s*)?PartyRoleGrant\b"
    r"|PartyRoleGrant\.__table__\s*\.delete"
    r"|DELETE\s+FROM\s+(public\.)?party_role_grants\b",
    re.IGNORECASE,
)
_ONE_ROAD = "identity_storage.py"


def _removing(text: str) -> bool:
    return bool(_REMOVES.search(text))


def test_the_check_sees_the_ways_to_write_it() -> None:
    assert _removing("db.execute(delete(PartyRoleGrant).where(x))")
    assert _removing("delete(\n    cast(Table, PartyRoleGrant.__table__))")
    assert _removing('text("delete from public.party_role_grants")')
    assert not _removing("delete(PartyRoleGrantHistory)")


def test_only_one_road_takes_a_grant_away() -> None:
    found = [
        str(path.relative_to(ROOT))
        for top in ("packages", "app", "scripts")
        for path in (ROOT / top).rglob("*.py")
        if path.name != _ONE_ROAD
        and not {"versions", "tests"} & set(path.parts)
        and _removing(path.read_text(encoding="utf-8"))
    ]
    assert found == []
