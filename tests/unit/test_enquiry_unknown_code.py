"""'Unknown code' goes once a campaign with that code exists."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_sales import intake


class _Db:
    def __init__(self, rows: list[tuple[object, str]]) -> None:
        self.rows = rows

    def execute(self, _statement: object) -> "_Db":
        return self

    def all(self) -> list[tuple[object, str]]:
        return self.rows


def test_a_code_known_later_is_no_longer_said_to_be_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known, unknown = uuid4(), uuid4()
    db = _Db([(known, "xmas"), (unknown, "nobody")])
    asked = SimpleNamespace(
        target=lambda _db, _tenant, code: uuid4() if code == "xmas" else None
    )
    monkeypatch.setattr(
        intake,
        "active_contributions",
        lambda point: (asked,) if point == intake.LINK_CAMPAIGN_POINT else (),
    )
    said = intake._code_note(db, SimpleNamespace(tenant_id=uuid4()), [], None)
    assert said == {unknown: "Unknown code"}


def test_nobody_gives_campaigns_so_nothing_is_said_and_the_code_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(intake, "active_contributions", lambda _point: ())
    db = _Db([(uuid4(), "nobody")])
    assert intake._code_note(db, SimpleNamespace(tenant_id=uuid4()), [], None) == {}
    kept = intake._origin_columns(None, uuid4(), intake.Origin("SPRING"))
    assert (kept["campaign_code"], kept["campaign_id"]) == ("SPRING", None)
