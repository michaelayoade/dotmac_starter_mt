"""D-1759: a change shown before it is done is headed by what a person calls
the record, not by its stored title. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import action_preview


@pytest.mark.parametrize(
    ("columns", "head"), [(("ref",), "Made Up, account 2"), ((), "")]
)
def test_the_heading_is_the_computed_name_for_who_sees_the_title(
    monkeypatch: pytest.MonkeyPatch, columns: tuple[str, ...], head: str
) -> None:
    table = sa.Table(
        "accounts",
        sa.MetaData(),
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid),
        sa.Column("ref", sa.String),
    )
    data = SimpleNamespace(
        columns=[SimpleNamespace(name=n, permission=None) for n in columns]
    )
    monkeypatch.setattr(action_preview, "dataset_for", lambda *a: data)
    monkeypatch.setattr(action_preview, "_ids_seen", lambda *a: ())
    monkeypatch.setattr(action_preview, "record_shown", lambda *a: None)
    monkeypatch.setattr(action_preview, "retired_said", lambda *a: "Made Up, account 2")
    row = SimpleNamespace(ref="customer:x:2")
    db = SimpleNamespace(execute=lambda _q: SimpleNamespace(one_or_none=lambda: row))
    ctx = SimpleNamespace(
        db=db,
        tenant_id=uuid4(),
        actor_id=str(uuid4()),
        audience=action_preview.STAFF,
        can=lambda _right: True,
    )
    kind = SimpleNamespace(
        read="zzm.account.read", code="account", name="Account", title="ref"
    )
    line = SimpleNamespace(action="changed", entity_id=str(uuid4()))
    shown = action_preview._shown(
        ctx, (kind, SimpleNamespace(__table__=table)), line, []
    )
    assert shown is not None
    assert shown.title == head
