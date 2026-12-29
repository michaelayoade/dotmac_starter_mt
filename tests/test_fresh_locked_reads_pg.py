"""A locked read gives the row as it is now, and keeps unsaved changes.

Real PostgreSQL, two connections, made-up rows.
"""

from __future__ import annotations

import ast
import asyncio
import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from dotmac_kernel import locked_reads
from dotmac_kernel.locked_reads import (
    UnsavedLockedReadError,
    install_fresh_locked_reads,
)
from sqlalchemy import ForeignKey, create_engine, event, select, text
from sqlalchemy.exc import InvalidRequestError, MissingGreenlet
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    aliased,
    joinedload,
    lazyload,
    load_only,
    mapped_column,
    raiseload,
    relationship,
    selectinload,
    with_loader_criteria,
)

URL = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs PostgreSQL")


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "lr_account"
    id: Mapped[int] = mapped_column(primary_key=True)
    balance: Mapped[int]
    note: Mapped[str]
    lines: Mapped[list[Line]] = relationship(
        back_populates="account", order_by="Line.id"
    )


class Line(Base):
    __tablename__ = "lr_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("lr_account.id"))
    quantity: Mapped[int]
    account: Mapped[Account] = relationship(back_populates="lines")
    tags: Mapped[list[Tag]] = relationship()


class Tag(Base):
    """Two steps from an account: only a wildcard under its lines reaches it."""

    __tablename__ = "lr_tag"
    id: Mapped[int] = mapped_column(primary_key=True)
    line_id: Mapped[int] = mapped_column(ForeignKey("lr_line.id"))
    quantity: Mapped[int]


class Holder(Base):
    """Loads its part without being asked."""

    __tablename__ = "lr_holder"
    id: Mapped[int] = mapped_column(primary_key=True)
    balance: Mapped[int]
    parts: Mapped[list[Part]] = relationship(lazy="selectin")


class Shelf(Base):
    """An account's lines again, never loaded unasked."""

    __tablename__ = "lr_shelf"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("lr_account.id"))
    unasked: Mapped[list[Line]] = relationship(
        primaryjoin="foreign(Line.account_id) == Shelf.account_id",
        lazy="noload",
        viewonly=True,
    )
    owner: Mapped[Account] = relationship(lazy="noload", viewonly=True)
    refusing: Mapped[list[Line]] = relationship(
        primaryjoin="foreign(Line.account_id) == Shelf.account_id",
        lazy="raise",
        viewonly=True,
    )


class Part(Base):
    __tablename__ = "lr_part"
    id: Mapped[int] = mapped_column(primary_key=True)
    holder_id: Mapped[int] = mapped_column(ForeignKey("lr_holder.id"))
    quantity: Mapped[int]


_LOCKED = select(Account).where(Account.id == 1).with_for_update()


@pytest.fixture(scope="module")
def engine():
    install_fresh_locked_reads()
    install_fresh_locked_reads()  # safe to repeat
    made = create_engine(URL)
    Base.metadata.drop_all(made)
    Base.metadata.create_all(made)
    yield made
    Base.metadata.drop_all(made)
    made.dispose()


@pytest.fixture(autouse=True)
def rows(engine):
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE lr_shelf, lr_tag, lr_line, lr_account, lr_part,"
                " lr_holder CASCADE"
            )
        )
        connection.execute(
            text("INSERT INTO lr_account VALUES (1, 100, 'n'), (2, 100, 'n')")
        )
        connection.execute(text("INSERT INTO lr_line VALUES (1, 1, 5), (2, 1, 5)"))
        connection.execute(text("INSERT INTO lr_tag VALUES (1, 1, 5)"))
        connection.execute(text("INSERT INTO lr_shelf VALUES (1, 1)"))
        connection.execute(text("INSERT INTO lr_holder VALUES (1, 100)"))
        connection.execute(text("INSERT INTO lr_part VALUES (1, 1, 5)"))


@pytest.fixture(autouse=True)
def mode(monkeypatch):
    monkeypatch.setattr(locked_reads, "_refuse", False)
    return monkeypatch


@pytest.fixture
def session(engine):
    with Session(engine, autoflush=False) as made:
        yield made
        made.rollback()


def _elsewhere(engine, statement: str) -> None:
    """Another connection changes the row and commits."""
    with engine.begin() as connection:
        connection.execute(text(statement))


_CHANGE = "UPDATE lr_account SET balance = 10 WHERE id = 1"
_READS = {
    "scalars": lambda s: s.scalars(_LOCKED).one(),
    "query": lambda s: s.query(Account).filter_by(id=1).with_for_update().one(),
    "first": lambda s: s.query(Account)
    .filter(Account.id == 1)
    .with_for_update()
    .first(),
    "get": lambda s: s.get(Account, 1, with_for_update=True),
    "for-share": lambda s: s.scalars(
        select(Account).where(Account.id == 1).with_for_update(read=True)
    ).one(),
    "skip-locked": lambda s: s.scalars(
        select(Account).where(Account.id == 1).with_for_update(skip_locked=True)
    ).one(),
    "alias": lambda s: s.scalars(
        select(aliased(Account)).filter_by(id=1).with_for_update()
    ).one(),
    "raiseload-all": lambda s: s.scalars(_LOCKED.options(raiseload("*"))).one(),
    "tenant-filter": lambda s: s.scalars(
        _LOCKED.options(with_loader_criteria(Account, Account.id > 0))
    ).one(),
}


@pytest.mark.parametrize("read", _READS.values(), ids=_READS)
def test_a_locked_read_gives_the_new_value(engine, session, read) -> None:
    held = session.get(Account, 1)
    assert held.balance == 100
    _elsewhere(engine, _CHANGE)
    assert read(session) is held
    assert held.balance == 10


def test_a_read_without_a_lock_is_as_before(engine, session) -> None:
    held = session.get(Account, 1)
    assert held.balance == 100
    _elsewhere(engine, _CHANGE)
    session.scalars(select(Account).where(Account.id == 1)).one()
    assert held.balance == 100


def test_a_lock_on_columns_is_not_repaired(engine, session) -> None:
    held = session.get(Account, 1)
    held.note = "mine"  # no object is loaded, so nothing to guard either
    _elsewhere(engine, _CHANGE)
    locked_reads._refuse = True
    session.execute(select(Account.id).with_for_update()).all()
    assert (held.balance, held.note) == (100, "mine")


def test_an_unlocked_read_after_the_lock_is_not_repaired(engine, session) -> None:
    """A stated limit: rows added up after a parent's lock keep held values."""
    line = session.get(Line, 1)
    _elsewhere(engine, "UPDATE lr_line SET quantity = 3 WHERE id = 1")
    session.scalars(_LOCKED).one()
    session.scalars(select(Line)).all()
    assert line.quantity == 5


def test_a_wildcard_that_loads_nothing_guards_nothing(session, mode) -> None:
    mode.setattr(locked_reads, "_refuse", True)
    _line_changed(session)
    session.scalars(_LOCKED.options(lazyload("*"))).all()


def test_from_statement_and_refresh_are_left_alone(engine, session, mode) -> None:
    """A text lock keeps held values; `refresh` overwrites by itself, unguarded."""
    mode.setattr(locked_reads, "_refuse", True)
    held = session.get(Account, 1)
    _elsewhere(engine, _CHANGE)
    held.note = "mine"
    session.scalars(
        select(Account).from_statement(
            text("SELECT * FROM lr_account WHERE id = 1 FOR UPDATE")
        )
    ).one()
    assert (held.balance, held.note) == (100, "mine")
    session.refresh(held, with_for_update=True)
    assert (held.balance, held.note) == (10, "n")


def test_the_lines_of_a_locked_parent_are_read_again(engine, session) -> None:
    held = session.get(Account, 1)
    assert [line.quantity for line in held.lines] == [5, 5]
    _elsewhere(engine, "UPDATE lr_line SET quantity = 0")
    session.scalars(_LOCKED).one()
    assert [line.quantity for line in held.lines] == [0, 0]


def _changed(session) -> Account:
    held = session.get(Account, 1)
    held.note = "mine"
    return held


def _appended(session) -> Account:
    held = session.get(Account, 1)
    held.lines.append(Line(id=9, quantity=1))
    return held


def _line_changed(session) -> Line:
    line = session.get(Line, 1)
    line.quantity = 77
    return line


def _tag_changed(session) -> Tag:
    tag = session.get(Tag, 1)
    tag.quantity = 77
    return tag


_UNSAVED = {
    "change": (_changed, _LOCKED, lambda o: o.note == "mine"),
    "new-line": (_appended, _LOCKED, lambda o: len(o.lines) == 3),
    "line-under-selectinload": (
        _line_changed,
        _LOCKED.options(selectinload(Account.lines)),
        lambda o: o.quantity == 77,
    ),
    "line-under-wildcard": (
        _line_changed,
        _LOCKED.options(selectinload("*")),
        lambda o: o.quantity == 77,
    ),
    "line-under-wildcard-joined": (
        _line_changed,
        select(Account).options(joinedload("*")).with_for_update(of=Account),
        lambda o: o.quantity == 77,
    ),
    "tag-under-nested-wildcard": (
        _tag_changed,
        _LOCKED.options(selectinload(Account.lines).selectinload("*")),
        lambda o: o.quantity == 77,
    ),
    "line-under-joinedload": (
        _line_changed,
        select(Account).options(joinedload(Account.lines)).with_for_update(of=Account),
        lambda o: o.quantity == 77,
    ),
    "explicit-populate": (
        _changed,
        _LOCKED.execution_options(populate_existing=True),
        None,
    ),
}


@pytest.mark.parametrize("case", _UNSAVED)
def test_a_test_process_refuses_an_unsaved_change(session, mode, case) -> None:
    change, statement, _ = _UNSAVED[case]
    mode.setattr(locked_reads, "_refuse", True)
    change(session)
    with pytest.raises(UnsavedLockedReadError, match="test_fresh_locked_reads_pg"):
        session.execute(statement).unique().all()


@pytest.mark.parametrize("case", [c for c in _UNSAVED if c != "explicit-populate"])
def test_a_live_process_keeps_the_change_and_says_where(session, caplog, case) -> None:
    change, statement, kept = _UNSAVED[case]
    held = change(session)
    with caplog.at_level(logging.WARNING, logger="dotmac_kernel.locked_reads"):
        session.execute(statement).unique().all()
    assert kept(held)
    said = caplog.text
    assert "unsaved changes to" in said and "test_fresh_locked_reads_pg" in said
    assert "mine" not in said and "77" not in said.split(" at ")[0]


def test_an_explicit_populate_keeps_what_it_did_in_a_live_process(
    session, caplog
) -> None:
    held = _changed(session)
    with caplog.at_level(logging.WARNING, logger="dotmac_kernel.locked_reads"):
        session.execute(_UNSAVED["explicit-populate"][1]).all()
    assert held.note == "n" and "unsaved changes" in caplog.text


def test_a_part_that_loads_by_default_is_guarded(session, mode) -> None:
    mode.setattr(locked_reads, "_refuse", True)
    part = session.get(Part, 1)
    part.quantity = 77
    with pytest.raises(UnsavedLockedReadError, match="Part"):
        session.scalars(select(Holder).with_for_update()).all()


def test_an_unrelated_unsaved_change_does_not_stop_the_read(
    engine, session, mode
) -> None:
    mode.setattr(locked_reads, "_refuse", True)
    held = session.get(Account, 1)
    session.get(Holder, 1).balance = 1  # another class, not loaded by the read
    _elsewhere(engine, _CHANGE)
    session.scalars(_LOCKED).one()
    assert held.balance == 10


def test_a_value_set_to_what_it_was_is_not_a_change(engine, session, mode) -> None:
    mode.setattr(locked_reads, "_refuse", True)
    held = session.get(Account, 1)
    held.note = "n"
    _elsewhere(engine, _CHANGE)
    session.scalars(_LOCKED).one()
    assert held.balance == 10


def test_a_flushed_change_stays_and_the_read_is_fresh(session, mode) -> None:
    mode.setattr(locked_reads, "_refuse", True)
    held = _changed(session)
    session.flush()
    session.scalars(_LOCKED).one()
    assert held.note == "mine"


def test_a_session_that_flushes_by_itself_is_not_refused(engine, mode) -> None:
    mode.setattr(locked_reads, "_refuse", True)
    with Session(engine) as session:
        held = _changed(session)
        session.scalars(_LOCKED).one()
        assert held.note == "mine"
        held.note = "again"
        with session.no_autoflush, pytest.raises(UnsavedLockedReadError):
            session.scalars(_LOCKED).one()
        session.rollback()


def test_an_async_session(engine) -> None:
    async def run() -> int:
        made = create_async_engine(URL)
        try:
            async with AsyncSession(made, autoflush=False) as session:
                held = await session.get(Account, 1)
                assert held is not None and held.balance == 100
                _elsewhere(engine, _CHANGE)
                await session.scalars(_LOCKED)
                return held.balance
        finally:
            await made.dispose()

    assert asyncio.run(run()) == 10


def test_without_the_listener_the_old_value_stays(engine) -> None:
    """The control: this is what the listener is for."""
    event.remove(Session, "do_orm_execute", locked_reads._fresh)
    try:
        with Session(engine, autoflush=False) as session:
            held = session.get(Account, 1)
            assert held.balance == 100
            _elsewhere(engine, _CHANGE)
            session.scalars(_LOCKED).one()
            assert held.balance == 100
    finally:
        install_fresh_locked_reads()


_PROCESS = """
    import sys
    from sqlalchemy.orm import Session
    exec(sys.argv[1])
    from dotmac_kernel import locked_reads
    from sqlalchemy import event
    print(event.contains(Session, "do_orm_execute", locked_reads._fresh))
"""


@pytest.mark.parametrize(
    "installed, has",
    [
        ("pass", "False"),
        (
            "from dotmac_kernel.monitoring.scrub import install_redaction as i; i()",
            "True",
        ),
        ("from dotmac_kernel.logging import setup_logging; setup_logging()", "True"),
    ],
    ids=["not-installed", "redaction", "log-set-up"],
)
def test_the_log_set_ups_install_it(installed, has) -> None:
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", textwrap.dedent(_PROCESS), installed],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.split()[-1] == has


def test_the_key_command_installs_it() -> None:
    """`app_keys` sets up no log, so it installs the listener itself."""
    run = """
        import argparse
        from dotmac_kernel import app_keys
        try:
            app_keys._run(argparse.Namespace(load=["no_such_module"]), print)
        except ModuleNotFoundError:
            pass
    """
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", textwrap.dedent(_PROCESS), textwrap.dedent(run)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.split()[-1] == "True"


def _calls(node: ast.AST, name: str) -> int:
    return sum(
        isinstance(call, ast.Call) and getattr(call.func, "id", None) == name
        for call in ast.walk(node)
    )


def test_every_place_that_cleans_errors_installs_it_too() -> None:
    """The probes and set-ups that open a database install both, side by side."""
    root = Path(__file__).resolve().parents[1]
    places, short = set(), []
    for base in ("packages", "scripts", "app"):
        for path in sorted((root / base).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            if "install_database_error_cleaning()" not in source:
                continue
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, ast.FunctionDef):
                    continue
                cleaned = _calls(node, "install_database_error_cleaning")
                if not cleaned:
                    continue
                places.add(path.name)
                if _calls(node, "install_fresh_locked_reads") != cleaned:
                    short.append(f"{path.relative_to(root)}:{node.name}")
    assert not short
    assert places >= {
        "app_keys.py",
        "logs.py",
        "scrub.py",
        "check_kernel_runtime_composition_seam.py",
        "verify_learning_installed.py",
    }


_SHELF = select(Shelf).where(Shelf.id == 1).with_for_update()
_LOADED = select(Shelf).options(
    selectinload(Shelf.unasked),
    selectinload(Shelf.owner),
    selectinload(Shelf.refusing),
)


@pytest.mark.parametrize(
    "locked",
    [
        _SHELF,
        _SHELF.options(joinedload(Shelf.refusing)).with_for_update(of=Shelf),
    ],
    ids=["plain", "beside-a-joined-load"],
)
def test_a_loaded_noload_relation_keeps_its_content(engine, session, locked) -> None:
    held = session.scalars(_LOADED).one()
    before, owner = list(held.unasked), held.owner
    assert len(before) == 2 and owner is not None
    _elsewhere(engine, "UPDATE lr_shelf SET account_id = 2 WHERE id = 1")
    got = session.scalars(locked).unique().one()
    assert got is held and held.account_id == 2
    assert held.unasked == before and held.owner is owner


def test_a_noload_relation_asked_for_is_read_again(engine, session) -> None:
    held = session.scalars(_LOADED).one()
    _elsewhere(engine, "UPDATE lr_shelf SET account_id = 2 WHERE id = 1")
    session.scalars(_SHELF.options(selectinload(Shelf.unasked))).one()
    assert held.unasked == []  # account 2 has no lines


def test_a_loaded_raise_relation_says_so_afterwards(session) -> None:
    held = session.scalars(_LOADED).one()
    assert len(held.refusing) == 2
    session.scalars(_SHELF).one()
    with pytest.raises(InvalidRequestError, match="Shelf.refusing.*lazy='raise'"):
        _ = held.refusing


def test_a_loaded_lazy_relation_raises_in_an_async_session(engine) -> None:
    """A clear stop, not old or empty content: load it with the locked read."""

    async def run() -> None:
        made = create_async_engine(URL)
        try:
            async with AsyncSession(made, autoflush=False) as session:
                again = _LOCKED.options(selectinload(Account.lines))
                held = (await session.scalars(again)).one()
                await session.scalars(_LOCKED)
                with pytest.raises(MissingGreenlet):
                    _ = held.lines
                await session.scalars(again)
                assert len(held.lines) == 2
        finally:
            await made.dispose()

    asyncio.run(run())


def test_a_column_left_out_keeps_the_held_value(engine, session) -> None:
    """A stated limit of `load_only` and `defer`."""
    held = session.get(Account, 1)
    _elsewhere(engine, "UPDATE lr_account SET balance = 10, note = 'new'")
    session.scalars(_LOCKED.options(load_only(Account.balance))).one()
    assert (held.balance, held.note) == (10, "n")
