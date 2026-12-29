"""The owner's words for a table that is no record."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import table_words

from scripts import relationship_contract
from scripts.relationship_contract import (
    NOT_SAID,
    _by_hand,
    unnamed_reads,
    writes_of,
    wrong_words,
)


def _model(name):
    return type(name, (), {"__table__": SimpleNamespace(fullname=name)})


def _said(*commands):
    manifest = SimpleNamespace(
        permissions=(SimpleNamespace(code="a.read"),),
        commands=("a.thing.pay",),
        jobs=(SimpleNamespace(code="a.sweep"),),
        tasks=(SimpleNamespace(code="charge_one"),),
        event_handlers=(),
    )
    action = SimpleNamespace(code="close")
    kind = SimpleNamespace(
        read="a.read", code="thing", lifecycle=SimpleNamespace(actions=(action,))
    )
    return SimpleNamespace(
        modules={"a": manifest},
        commands=list(commands),
        kinds={"thing": (kind, None)},
        lists={"a.rows": SimpleNamespace(actions=(SimpleNamespace(code="tick"),))},
        points={"a.kinds": None},
        carried=set(),
    )


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(table_words, "_SAID", {})


def test_it_is_said_whole_or_not_at_all() -> None:
    with pytest.raises(ValueError):
        table_words.say(_model("t"), written_by=("a.thing.pay",))
    with pytest.raises(ValueError):
        table_words.say(_model("t"), written_by=(), shown=False)
    with pytest.raises(ValueError):
        table_words.say(_model("t"), written_by=("w",), read=("a.read",), shown=False)


def test_whoever_shows_the_table_says_who_sees_it() -> None:
    with pytest.raises(ValueError):
        table_words.say(_model("t"), written_by=("w",), read=("a.read",))


def test_jobs_and_tasks_are_named_with_their_module_once() -> None:
    model = _model("t")
    table_words.say(model, written_by=("a.sweep", "a.charge_one"), shown=False)
    assert not wrong_words(_said(), table_words.said(model.__table__))


def test_a_right_or_a_writer_that_is_not_there_is_refused() -> None:
    model = _model("t")
    table_words.say(model, read=("a.none",), written_by=("a.thing.none",), sees="x")
    assert len(wrong_words(_said(), table_words.said(model.__table__))) == 2


def test_a_named_command_must_write_the_table() -> None:
    model = _model("t")
    table_words.say(model, read=("a.read",), written_by=("a.thing.pay",), sees="x")
    other = SimpleNamespace(name="a.thing.pay", writes=())
    assert wrong_words(_said(other), table_words.said(model.__table__))


def test_the_answers_are_marked_by_hand_and_a_declared_write_stays() -> None:
    model = _model("t")
    table_words.say(model, written_by=("a.sweep",), shown=False)
    out = {"read": NOT_SAID, "write": "a.own", "visibility": NOT_SAID}
    _by_hand(out, SimpleNamespace(module="a"), _said(), model.__table__)
    assert out["write"] == "a.own"
    assert out["read"].startswith("by hand: shown nowhere")


def test_a_function_that_writes_is_named_by_its_path() -> None:
    model = _model("t")
    table_words.say(
        model,
        written_by=("dotmac_kernel.table_words:say", "dotmac_kernel.table_words:no"),
        shown=False,
    )
    assert len(wrong_words(_said(), table_words.said(model.__table__))) == 1


def test_a_declared_action_is_a_writer() -> None:
    model = _model("t")
    table_words.say(model, written_by=("a.thing.close", "a.rows.tick"), shown=False)
    assert not wrong_words(_said(), table_words.said(model.__table__))


def test_a_command_that_writes_it_and_is_not_named_is_refused() -> None:
    model = _model("t")
    table_words.say(model, written_by=("a.sweep",), shown=False)
    command = SimpleNamespace(name="a.thing.pay", writes=(model,))
    assert wrong_words(_said(command), table_words.said(model.__table__))


def test_a_writer_named_as_a_function_is_only_said() -> None:
    model = _model("t")
    table_words.say(model, written_by=("dotmac_kernel.table_words:say",), shown=False)
    out = {"read": NOT_SAID, "write": NOT_SAID, "visibility": NOT_SAID}
    _by_hand(out, SimpleNamespace(module="a"), _said(), model.__table__)
    assert "said, not enforced: " in out["write"]


def test_a_link_says_what_it_shows_and_when_it_ends() -> None:
    with pytest.raises(ValueError):
        table_words.by_link("the offer", ends=" ")
    assert "nothing else" in table_words.by_link("the offer", ends="on acceptance")


def test_a_right_that_differs_by_row_names_its_point() -> None:
    model = _model("t")
    table_words.say(
        model,
        read=(table_words.entry_right("a.kinds"), table_words.entry_right("a.none")),
        written_by=("a.sweep",),
        sees="x",
    )
    assert len(wrong_words(_said(), table_words.said(model.__table__))) == 1


def test_a_table_only_a_link_shows_names_no_staff_right() -> None:
    model = _model("t")
    link = table_words.by_link("the questions", ends="on closing")
    table_words.say(model, written_by=("a.sweep",), sees=link)
    out = {"read": NOT_SAID, "write": NOT_SAID, "visibility": NOT_SAID}
    _by_hand(out, SimpleNamespace(module="a"), _said(), model.__table__)
    assert out["read"] == "by hand: no staff page shows it"


def test_an_action_a_module_s_function_carries_is_not_compared() -> None:
    model = _model("t")
    table_words.say(model, written_by=("a.thing.pay",), shown=False)
    command = SimpleNamespace(name="a.thing.pay", writes=(_model("other"),))
    said = _said(command)
    said.carried = {"a.thing.pay"}
    assert not wrong_words(said, table_words.said(model.__table__))


def test_a_table_nothing_writes_any_more_is_said_so() -> None:
    model = _model("t")
    table_words.say(model, written_by=(table_words.NOTHING,), shown=False)
    assert not wrong_words(_said(), table_words.said(model.__table__))


def _kept_model():
    table = SimpleNamespace(fullname="mod_x.old_rows")
    return type("OldRow", (), {"__table__": table, "__module__": "dotmac_x.models"})


_IMPORTED = (
    "from sqlalchemy import select, update\nfrom dotmac_x.models import OldRow\n"
)


@pytest.mark.parametrize(
    "body",
    [
        "def f(db):\n    db.add(OldRow(id=1))\n",
        "def f(db):\n    db.execute(update(OldRow).values(state=1))\n",
        "def f(db):\n    db.execute(OldRow.__table__.delete())\n",
        "def f(db):\n    db.query(OldRow).filter().delete()\n",
        "def f(db):\n    row = db.get(OldRow, 1)\n    row.state = 1\n",
        "def f(db):\n    for r in db.scalars(select(OldRow)):\n        db.delete(r)\n",
        "def f(db):\n    q = select(OldRow)\n    for r in db.scalars(q).all():\n"
        "        r.n += 1\n",
        "def f(row: OldRow):\n    setattr(row, 'state', 1)\n",
        "def f(db):\n    db.execute(text('UPDATE mod_x.old_rows SET n = 1'))\n",
    ],
)
def test_a_write_by_a_plain_function_is_found(body) -> None:
    assert writes_of(_IMPORTED + body, "dotmac_x.jobs", _kept_model())


@pytest.mark.parametrize(
    "body",
    [
        "def f(db):\n    return db.scalars(select(OldRow)).all()\n",
        "def f(db):\n    return db.scalar(select(OldRow.id))\n",
        "def f(db):\n    old = db.get(OldRow, 1)\n    new = Other(of=old.id)\n"
        "    new.state = 1\n",
    ],
)
def test_reading_it_is_no_write(body) -> None:
    assert not writes_of(_IMPORTED + body, "dotmac_x.jobs", _kept_model())


def test_another_class_of_the_same_name_is_not_taken() -> None:
    source = "from dotmac_y.models import OldRow\n\ndef f(db):\n    OldRow()\n"
    assert not writes_of(source, "dotmac_y.jobs", _kept_model())


def test_nothing_is_not_believed_while_a_function_writes(monkeypatch) -> None:
    source = _IMPORTED + "def f(db):\n    db.add(OldRow())\n"
    found = (("dotmac_x.jobs", "packages/x/jobs.py", source),)
    monkeypatch.setattr(relationship_contract, "_sources", lambda: found)
    model = _kept_model()
    table_words.say(model, written_by=(table_words.NOTHING,), shown=False)
    (wrong,) = wrong_words(_said(), table_words.said(model.__table__))
    assert "packages/x/jobs.py:4" in wrong


def test_nothing_stands_alone() -> None:
    with pytest.raises(ValueError):
        table_words.say(
            _model("t"), written_by=(table_words.NOTHING, "a.sweep"), shown=False
        )


def test_a_table_a_money_check_names_is_read_by_who_solves_it(monkeypatch) -> None:
    check = SimpleNamespace(code="a.sums", sql="SELECT 1 FROM mod_a.paid WHERE 1")
    monkeypatch.setattr("dotmac_kernel.money_checks.money_checks", lambda: (check,))
    monkeypatch.setattr("dotmac_kernel.money_checks.money_totals", lambda: ())
    for words in ({"shown": False}, {"read": ("a.read",), "sees": "x"}):
        model = _model("mod_a.paid")
        table_words.say(model, written_by=("a.sweep",), **words)
        found = wrong_words(_said(), table_words.said(model.__table__))
        assert any("accounting.exception.read" in f for f in found)
    # a longer name is another table
    model = _model("mod_a.pai")
    table_words.say(model, written_by=("a.sweep",), shown=False)
    assert not wrong_words(_said(), table_words.said(model.__table__))


def test_a_check_that_is_a_function_names_what_it_reads(monkeypatch) -> None:
    silent = SimpleNamespace(code="a.silent", sql="", rows=len, tables=())
    named = SimpleNamespace(code="a.named", sql="", rows=len, tables=("mod_a.paid",))
    monkeypatch.setattr(
        "dotmac_kernel.money_checks.money_checks", lambda: (silent, named)
    )
    monkeypatch.setattr("dotmac_kernel.money_checks.money_totals", lambda: ())
    assert len(unnamed_reads(("mod_a.paid",))) == 1
    assert len(unnamed_reads(())) == 2
    model = _model("mod_a.paid")
    table_words.say(model, written_by=("a.sweep",), shown=False)
    assert "a.named" in wrong_words(_said(), table_words.said(model.__table__))[0]


def _tabled(name):
    table = SimpleNamespace(fullname=name, name=name)
    return type(name, (), {"__table__": table})


def test_how_the_rows_go_is_kept() -> None:
    model = _tabled("t")
    table_words.say(model, written_by=("a.sweep",), shown=False, goes="after a day")
    held = table_words.said(model.__table__)
    assert held is not None and held.goes == "after a day"


def test_a_record_says_its_own_end(monkeypatch) -> None:
    monkeypatch.setattr("dotmac_kernel.doctype.kind_of", lambda table: object())
    with pytest.raises(ValueError, match="definition"):
        table_words.say(_tabled("t"), written_by=("w",), shown=False, goes="x")
    monkeypatch.setattr("dotmac_kernel.doctype.kind_of", lambda table: None)
    with pytest.raises(ValueError, match="never removed"):
        table_words.say(
            _tabled("audit_events"), written_by=("w",), shown=False, goes="x"
        )
