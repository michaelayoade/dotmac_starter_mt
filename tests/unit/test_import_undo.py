"""Undo of an import: when a run may be undone, why a record stays, and what an
owner's one line does."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_customers import commands, standing
from dotmac_customers.contracts import Conflict
from dotmac_customers.resource import ACCOUNT
from dotmac_imports import definitions
from dotmac_imports.contracts import FieldDeclarationError, FieldSet, FieldSpec
from dotmac_imports.definitions import why_not
from dotmac_imports.kinds import ImportKind
from dotmac_imports.take_back import TakeBack
from dotmac_imports.undo import refusal_of
from dotmac_kernel import doctype_resource
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.taken_back import switched_off
from sqlalchemy.orm import Session

_FINE = {
    "dry_run": False,
    "status": "completed",
    "ok_rows": 2,
    "undone": False,
    "offered": True,
}


def test_an_applied_run_of_a_kind_with_an_undo_may_be_undone() -> None:
    assert refusal_of(**_FINE) == ""


@pytest.mark.parametrize(
    "said",
    [
        {"offered": False},
        {"dry_run": True},
        {"status": "running"},
        {"ok_rows": 0},
        {"undone": True},
    ],
)
def test_no_undo_otherwise(said: dict[str, object]) -> None:
    assert refusal_of(**{**_FINE, **said})


@pytest.mark.parametrize(
    ("seen", "ended", "changed", "used", "stays"),
    [
        (True, False, False, [], ""),
        (False, False, False, [], "gone"),
        (True, True, False, [], "Already closed"),
        (True, False, False, ["invoices"], "invoices"),
        (True, False, True, [], "changed since"),
    ],
)
def test_only_a_record_nobody_changed_or_used_is_taken_back(
    seen: bool, ended: bool, changed: bool, used: list[str], stays: str
) -> None:
    why = why_not(seen=seen, ended=ended, changed=changed, used=used, how="Closed")
    assert why == "" if not stays else stays in why


def test_what_the_owner_says_stands_keeps_the_record() -> None:
    said = why_not(
        seen=True,
        ended=False,
        changed=False,
        used=[],
        how="Closed",
        stands="Something depends on it: visits.",
    )
    assert "visits" in said


@pytest.mark.parametrize(
    ("depends", "refuses"),
    [(["Planned visits"], None), ([], "this step is not possible now")],
)
def test_a_customer_who_cannot_be_closed_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, depends: list[str], refuses: str | None
) -> None:
    def act(*a: object, **k: object) -> None:
        raise Conflict(refuses or "not reached", refusal="transition")

    monkeypatch.setattr(standing, "depends_on", lambda *a: depends)
    monkeypatch.setattr(commands, "act_on_customer", act)
    ctx = SimpleNamespace(
        db=None,
        tenant_id=uuid.uuid4(),
        actor_id=str(uuid.uuid4()),
        can=lambda code: True,
    )
    with pytest.raises(SaidRefusal) as refused:
        ACCOUNT.taken_back.back(ctx, ACCOUNT, uuid.uuid4(), "key", "made-up")
    assert (refuses or "Planned visits") in refused.value.word.default


def test_a_money_import_declares_no_undo() -> None:
    nothing = lambda *a: []  # noqa: E731
    with pytest.raises(FieldDeclarationError, match="undo"):
        ImportKind(
            code="zz.money",
            name="Money",
            permission="zz.money.import",
            fields=FieldSet((FieldSpec("name", label="Name"),)),
            check=nothing,
            write=nothing,
            identity=nothing,
            exists=nothing,
            money=True,
            take_back=TakeBack("Closed", "Correct it.", nothing, nothing),
        )


@pytest.mark.parametrize(
    ("actions", "sent"),
    [
        (("switch_off",), ("switch_off", {})),
        (("change",), ("change", {"active": ""})),
    ],
)
def test_switching_off_goes_through_the_owners_own_action(
    monkeypatch: pytest.MonkeyPatch,
    actions: tuple[str, ...],
    sent: tuple[str, dict[str, str]],
) -> None:
    asked = []
    monkeypatch.setattr(
        doctype_resource,
        "send",
        lambda ctx, item, code, record, given, version, *, key: asked.append(
            (code, given, version)
        ),
    )
    spec = SimpleNamespace(
        actions=[SimpleNamespace(code=code) for code in actions],
        version=SimpleNamespace(read=lambda ctx, record: "v1"),
    )
    item = SimpleNamespace(kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)))
    said = switched_off("On its page.")
    said.back(SimpleNamespace(), item, uuid.uuid4(), "key", "Wrong file")
    assert asked == [(*sent, "v1")]
    assert said.done(SimpleNamespace(active=False))


_TENANT = uuid.uuid4()
_SAVE = datetime(2026, 1, 1, 9, 0, 0)


def _pointing(
    monkeypatch: pytest.MonkeyPatch, *made_at: datetime | None
) -> tuple[Session, uuid.UUID]:
    """A table of rows that point at one record, written at these times."""
    held = sa.Table(
        "zz_items",
        sa.MetaData(),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid()),
        sa.Column("category_id", sa.Uuid()),
        sa.Column("created_at", sa.DateTime()),
    )
    engine = sa.create_engine("sqlite://")
    held.create(engine)
    db = Session(engine)
    record = uuid.uuid4()
    for at in made_at:
        db.execute(
            held.insert().values(
                id=uuid.uuid4(),
                tenant_id=_TENANT,
                category_id=record,
                created_at=at,
            )
        )
    monkeypatch.setattr(
        definitions, "_referring", lambda model: [(held, held.c.category_id)]
    )
    return db, record


@pytest.mark.parametrize(
    ("made_at", "used"),
    [
        # what the import itself wrote does not hold the record
        ((_SAVE,), []),
        # an older record pointed here since, a newer one, one saying no time
        ((_SAVE, _SAVE - timedelta(days=30)), ["zz items"]),
        ((_SAVE + timedelta(seconds=1),), ["zz items"]),
        ((None,), ["zz items"]),
    ],
)
def test_what_points_at_it_and_is_not_the_imports_own_keeps_it(
    monkeypatch: pytest.MonkeyPatch,
    made_at: tuple[datetime | None, ...],
    used: list[str],
) -> None:
    db, record = _pointing(monkeypatch, *made_at)
    model = SimpleNamespace(__table__=None)
    found = definitions._used_in(db, _TENANT, model, record, _SAVE, frozenset())
    assert found == used


def test_changed_since_reads_when_a_line_was_written() -> None:
    """The import's own "New" line says the program's time, which is later than
    the save began: by that it would count as a change."""
    asked = []
    db = SimpleNamespace(scalar=asked.append)
    assert not definitions._changed_since(db, _TENANT, uuid.uuid4(), _SAVE)
    where = str(asked[0].whereclause)
    assert "audit_events.created_at >" in where and "occurred_at" not in where
