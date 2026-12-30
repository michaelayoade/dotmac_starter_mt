"""A table is defined, a detail of a named one, or technical with a reason."""

from __future__ import annotations

import ast
from pathlib import Path

from scripts.table_sort import (
    Table,
    _looped,
    sort,
    tables,
    unanswered,
    unloaded,
    used,
    writes,
)


def test_what_counts_as_an_answer() -> None:
    known = {
        name: Table("m", defined=name == "a") for name in ("a", "b", "c", "d", "e")
    }
    said = {
        "b": ("detail", "a"),
        "c": ("platform", "the operator's"),
        "d": ("detail", "nowhere"),
        "a": ("technical", "x"),
    }
    assert unanswered(known, said) == [
        "m | d",
        "m | e",
        "sort | a is no table here, or is now defined",
    ]


def test_the_sort_names_only_tables_that_are_here_and_not_defined() -> None:
    known = tables()
    assert [name for name in sort() if name not in known or known[name].defined] == []


def test_both_kinds_of_definition_are_seen(tmp_path: Path) -> None:
    source = tmp_path / "packages" / "dotmac-thing" / "src"
    source.mkdir(parents=True)
    (source / "models.py").write_text(
        "class A(Record):\n    __tablename__ = 'a'\n    __kind__ = kind()\n"
        "class B(Base):\n    __tablename__ = 'b'\n"
        "class C(Base):\n    __tablename__ = 'c'\n"
        "existing(B, kind())\n"
    )
    (source / "manifest.py").write_text("import models\n")
    assert {n: t.defined for n, t in tables(tmp_path).items()} == {
        "thing.a": True,
        "thing.b": True,
        "thing.c": False,
    }


def test_a_definition_nothing_loads_is_named_and_does_not_count(
    tmp_path: Path,
) -> None:
    source = tmp_path / "packages" / "dotmac-thing" / "src" / "dotmac_thing"
    source.mkdir(parents=True)
    (source / "manifest.py").write_text("from dotmac_thing import models\n")
    (source / "models.py").write_text("class B(Base):\n    __tablename__ = 'b'\n")
    (source / "record_kinds.py").write_text("existing(B, kind())\n")
    assert not tables(tmp_path)["thing.b"].defined
    assert unloaded(tmp_path) == [
        "packages/dotmac-thing/src/dotmac_thing/record_kinds.py | B is never loaded"
    ]
    (source / "manifest.py").write_text(
        "from dotmac_thing import models, record_kinds\n"
    )
    assert tables(tmp_path)["thing.b"].defined
    assert unloaded(tmp_path) == []


def test_every_definition_here_is_loaded() -> None:
    assert unloaded() == []


def test_the_sort_does_not_stand_against_the_code() -> None:
    known = {name: Table("m") for name in ("m.a", "m.b", "m.c", "m.d")}
    said = {
        "m.a": ("technical", "w"),
        "m.b": ("technical", "w"),
        "m.c": ("detail", "m.a"),
        "m.d": ("detail", "m.a"),
    }
    seen = {"m.a": {"shown": "web.py"}, "m.b": {"made": "service.py"}}
    assert unanswered(known, said, seen, {"m.c"}) == [
        "m | m.a | said technical: shown in web.py",
        "m | m.b | said technical: a person makes or ends it in service.py",
        "m | m.c | said detail: has a right of its own",
    ]


def test_what_a_person_does_is_read_from_the_source(tmp_path: Path) -> None:
    source = tmp_path / "packages" / "dotmac-m" / "src" / "dotmac_m"
    source.mkdir(parents=True)
    (tmp_path / "app").mkdir()
    (source / "service.py").write_text(
        "def hold(db, *, placed_by):\n    db.add(Hold(placed_by=placed_by))\n"
        "def count(db):\n    db.add(Count())\n"
    )
    (source / "web.py").write_text("def page(db):\n    return db.get(Line, 1)\n")
    known = {
        f"m.{table}": Table("m", model)
        for table, model in (("holds", "Hold"), ("counts", "Count"), ("lines", "Line"))
    }
    assert used(known, tmp_path) == {
        "m.holds": {"made": "dotmac_m/service.py"},
        "m.lines": {"shown": "dotmac_m/web.py"},
    }


def test_a_trail_is_written_only_by_the_files_it_names(tmp_path: Path) -> None:
    source = tmp_path / "packages" / "dotmac-m" / "src" / "dotmac_m"
    source.mkdir(parents=True)
    (tmp_path / "app").mkdir()
    (source / "record.py").write_text("def say(db):\n    db.add(Line())\n")
    known = {"m.lines": Table("m", "Line")}
    said = {"m.lines": ("trail", "dotmac_m/record.py; kept for good")}
    seen = {"m.lines": {"shown": "web.py"}}

    def listed(why: str = "") -> list[str]:
        lines = {"m.lines": ("trail", why)} if why else said
        return unanswered(known, lines, seen, set(), writes(known, tmp_path))

    assert listed() == []
    assert listed("dotmac_m/record.py;") == [
        "m | m.lines | said trail: say how long its rows are kept"
    ]
    (source / "web.py").write_text("def close(db):\n    db.execute(update(Line))\n")
    assert listed() == ["m | m.lines | said trail: also written in dotmac_m/web.py"]
    (source / "web.py").unlink()
    (source / "record.py").write_text("def say(db):\n    db.add(Line())\n")
    (source / "definitions.py").write_text("def press(db):\n    say(db)\n")
    assert listed() == [
        "m | m.lines | said trail: also written in dotmac_m/definitions.py "
        "(a person's road)"
    ]


def test_a_definition_made_in_a_loop_over_a_written_list_counts() -> None:
    loop = ast.parse(
        "for model, code in ((Team, 'a'), (Title, 'b')):\n    existing(model, code)"
    ).body[0]
    assert isinstance(loop, ast.For)
    assert _looped(loop) == {"Team", "Title"}


def test_a_row_a_person_changes_is_no_trail_whatever_the_line_names(
    tmp_path: Path,
) -> None:
    source = tmp_path / "packages" / "dotmac-m" / "src" / "dotmac_m"
    source.mkdir(parents=True)
    (tmp_path / "app").mkdir()
    (source / "service.py").write_text(
        "def _one(db) -> Line:\n    return db.get()\n"
        "def approve(db, approved_by_ref):\n"
        "    row = _one(db)\n    row.state = 'approved'\n"
    )
    known = {"m.lines": Table("m", "Line")}
    line = {"m.lines": ("trail", "dotmac_m/service.py; kept for good")}

    assert unanswered(known, line, {}, set(), writes(known, tmp_path)) == [
        "m | m.lines | said trail: not a trail: "
        "dotmac_m/service.py (a person changes it: approve)"
    ]


def test_a_left_over_table_is_written_only_by_the_files_it_names() -> None:
    known = {"m.lines": Table("m")}
    written = {"m.lines": {"dotmac_m/service.py (a person changes it: end)"}}

    def listed(why: str, seen: dict[str, str] | None = None) -> list[str]:
        said = {"m.lines": ("left", why)}
        return unanswered(known, said, {"m.lines": seen or {}}, written=written)

    named = "dotmac_m/service.py; kept without a record"
    assert listed(named) == []
    assert listed("nothing; kept without a record") == [
        "m | m.lines | said left: also written in dotmac_m/service.py"
    ]
    assert listed(named, {"shown": "dotmac_m/web.py"}) == [
        "m | m.lines | said left: shown in dotmac_m/web.py"
    ]
