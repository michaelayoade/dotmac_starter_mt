"""One set of cases for every relationship type, from the contract table.

The register (`dotmac_kernel.relationships`) names every relationship as
``type:module.kind.column>target``. `relationship_cases` gives the cases for
one of those names.

* link, child, details, related, shared, added fields, record button and report
  follow from the definitions and manifests (``manifests=``), so their cases
  need nothing from a module. Record buttons also need the application's record
  registry (`use_records`).
* action, event and application do something of the module's own that the
  declaration doesn't describe enough to play (what a command or an event is
  given), so the module gives one `Scene` with `add_scene`. The checks are the
  kit's: the columns of the contract table. Without its scene the case says
  "no scene" and fails.
* a contributed check or entry is in force only while its module is on, which
  the declaration shows; what the owner does with it, and a bookkeeping rule,
  take a `Scene` too.

As in `kind_conformance`, each case carries the fault that must make it fail.
For what is read from a definition the fault takes the protection away and the
thing is still done: the database key is dropped inside a transaction that is
undone (the server's owner, `use_owner`), and the checks the save makes are
made to say yes. `assert_relationship_case` also asks that the case then stops
on its own verdict, not on some other error.

A target is refused only when the refusal names the column or one of its keys.
A used record stays, goes with the other or has its link emptied as the column
declares it; the server's owner tries the removal in a transaction that is
undone, and one that can't be judged (`removal_unjudged`) has no case. What a
module does on purpose while switched off is no fault.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from dotmac_kernel import doctype, doctype_resource, lists
from dotmac_kernel.contributions import Absence, ContributionRegistry
from dotmac_kernel.doctype import Lifecycle, field_of
from dotmac_kernel.doctype_resource import (
    block_row,
    blocks_of,
    save_block,
    send,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import FIELD_ERROR_WORDS, FieldErrors
from dotmac_kernel.relationships import entry_name
from dotmac_kernel.report_declarations import ReportDefinition
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.commands import Actor, planted
from dotmac_kernel.testing.kind_conformance import (
    REFUSALS,
    Case,
    World,
    _sees_everything,
    assert_case,
    rights_of_kind,
)
from dotmac_kernel.testing.list_conformance import _query
from dotmac_kernel.testing.template_database import CLONE_PREFIX

#: The types that follow from the definitions, and those a module shows.
FROM_DEFINITION = ("link", "child", "details", "related", "extension", "shared")
SHOWN = ("action", "event", "application")

#: What a test of each kind has to prove.
PROVES = {
    "link": "an unknown or another company's target is refused; a used one stays",
    "child": "no line without its record; the record stays while it has lines",
    "details": "both ends refuse an unknown or another company's record and stay",
    "shared": "the record two modules use stays while either uses it",
    "related": "the list asked for one record shows that record's only",
    "added_fields": "only its own fields are taken; one row per record",
    "record_button": "listed on the record while its module is on, gone while off",
    "check": "the owner asks it and refuses on its no; not asked while off",
    "report": "offered while its module is on only; reads fields the data has",
    "bookkeeping_rule": "booked once; a refusal of the books leaves the record",
    "entry": "the owner uses it; not while its module is off",
    "action": "a refusal stops the sender; once per key; not done while off",
    "event": "a failure is tried again; done once; not done while off",
    "application": "a failure is tried again; done once; not done while off",
}


#: Which of the general properties a case of a definition proves. A case that
#: only reads a declaration back (listed, on, off, fields) proves none.
_PROVEN = {
    "unknown": "G1",
    "other-company": "G1",
    "used-stays": "G1",
    "goes-with-it": "G1",
    "emptied": "G1",
    "one-per-record": "G1",
    # that record's list shows only its own: not who sees it, so no G3
    "list": "list",
}
_DECLARED_ONLY = (
    "listed",
    "declared-on",
    "declared-off",
    "declared-still-asked",
    "fields",
    "scene",
)


def proves(case_id: str) -> str:
    """``G1`` to ``G9``, ``list``, or ``""`` where the case proves none."""
    name, _, suffix = case_id.rpartition(":")
    kind = name.partition(":")[0]
    if suffix in _DECLARED_ONLY:
        return ""
    if suffix in _PROVEN:
        return _PROVEN[suffix]
    if kind == "extension" and ".check." not in name:
        if name.endswith(">kernel.ledger"):
            return "G7"
        return "G1" if suffix == "refusal" else ""  # a module's own fields
    if suffix in ("refusal", "repeat", "off"):
        return {"action": "G8", "event": "G9", "application": "G9"}.get(kind, "G5")
    return ""


#: ``hook({"super": url, "app": url})``, run while a filled test database is
#: still there, before it is dropped.
_BEFORE_DROP: list[Callable[[Mapping[str, str]], None]] = []


def before_drop(hook: Callable[[Mapping[str, str]], None]) -> None:
    if hook not in _BEFORE_DROP:
        _BEFORE_DROP.append(hook)


def run_before_drop(database: Mapping[str, str]) -> None:
    for hook in _BEFORE_DROP:
        hook(database)


_OWNER: list[str] = []


def use_owner(url: str) -> None:
    """The server's owner: a counter-proof drops a key with it and undoes that.
    Unsaid, a case that needs it fails: no variable of the environment says it."""
    _OWNER[:] = [url]


def assert_relationship_case(case: Case, world: World) -> None:
    """`assert_case`, and with the protection taken out the case must stop on
    its own verdict: another error proves nothing about the protection."""
    planted_now: list[bool] = []
    other: list[Exception] = []

    @contextmanager
    def plant() -> Iterator[None]:
        with case.plant():
            planted_now.append(True)
            yield

    def run(world: World) -> None:
        try:
            case.run(world)
        except AssertionError:
            raise
        except Exception as error:
            if planted_now:
                other.append(error)
            raise

    assert_case(Case(case.id, run, plant), world)
    if other:
        raise AssertionError(
            f"{case.id}: with its protection taken out it stopped for another "
            f"reason: {other[0]!r}"
        )


def shape_of(found: Any, manifests: Any = ()) -> tuple[str, str]:
    """Which shared case fits the relationship ``found`` (a row of the
    register): ``("definition", "")`` it follows from the declaration alone,
    ``("scene", why)`` its module has to show it with `add_scene`,
    ``("none", why)`` no case fits."""
    if found.type in SHOWN:
        return "scene", "what it is given is the module's own"
    if found.from_key:
        return "none", "a database key to a table that is no record kind"
    if found.type == "related" and found.column.startswith("panel_"):
        return "scene", "what a panel draws is the record's own"
    if found.sort in ("check", "entry"):
        return "scene", "what its owner does with it is the owner's step"
    if found.sort == "bookkeeping_rule":
        return "scene", "what the step is given is the module's own"
    if found.sort in ("record_button", "report") or (
        found.sort == "added_fields" and found.source.endswith(".fields")
    ):
        return "definition", ""
    source = samples.resource_of_kind(found.source.rpartition(".")[2])
    target = samples.resource_of_kind(found.target.rpartition(".")[2])
    if found.type == "extension":
        if target is None or not any(
            b.model.__kind__.code == found.source.rpartition(".")[2]
            for b in blocks_of(target)
        ):
            return "none", "the record has no page that takes these fields"
        return "definition", ""
    if source is None:
        return "none", f"no resource makes a sample of {found.source}"
    if found.type == "related":
        if found.cardinality == "many" and source.data.code != found.source:
            return "none", f"no resource is the list {found.source}"
        if target is None:
            return "none", f"no resource makes a sample of {found.target}"
        if found.column not in {f.name for f in source.data.filters}:
            return "none", f"the list has no filter {found.column}"
        if not _given_on_create(source, found.column):
            return "none", f"{found.column} is not given when the record is made"
        return "definition", ""
    if target is None:
        return "none", f"no resource makes a sample of {found.target}"
    if not _given_on_create(source, found.column):
        return "none", f"{found.column} is not given when the record is made"
    return "definition", ""


#: Tables of which a trigger lets no row go, whoever asks.
_KEPT: set[str] = set()


def never_removed(*tables: str) -> None:
    """``schema.table`` names whose records a database trigger never lets go:
    nothing that names one has a removal to try."""
    _KEPT.update(tables)


def cannot_start(found: Any, context: Callable[[frozenset[str]], Any]) -> str:
    """Why the shared cases of ``found`` can't make their records; empty where
    every New they press was offered to the kit's person, with every box it
    needs. It goes the cases' own way through the samples and saves nothing
    (`samples.without_saving`), so it needs no database: what only a saved
    record can answer is said so. ``context``: a person holding those rights."""
    name = _name(found.id)
    try:
        with samples.without_saving():
            if name.type == "extension":
                owner, block = _block_of(name)
                said = block.model.__kind__
                rights = rights_of_kind(owner) | {said.read, said.change}
                samples.make_record(context(rights), owner, by_maker=True)
            else:
                item, above = _resource(name.source), _resource(name.target)
                target = samples.make_record(
                    context(rights_of_kind(above)), above, by_maker=True
                )
                # the person of the refusal cases holds the source's rights
                # alone; the list and the shared cases hold both
                rights = rights_of_kind(item)
                if name.type in ("related", "shared"):
                    rights |= rights_of_kind(above)
                samples.make_record(
                    context(rights), item, given={name.column: target}, by_maker=True
                )
    except ActionNotFound as error:
        return f"New is not offered to the kit's person: {error}"
    except (samples.NoSample, samples.NotOffered) as error:
        return str(error)
    except Exception as error:  # a sample that reads what was saved
        return f"only a run can tell: {type(error).__name__}: {error}"[:200]
    return ""


def cannot_start_from(
    found: Any, context: Callable[[frozenset[str]], Any]
) -> str | None:
    """For a relationship with a case of its own: why the New of the record it
    starts from is not offered, as `cannot_start` asks; empty where it is; None
    where its name says no such record. The case itself is not looked at."""
    item = _resource_or_none(_name(found.id).source)
    if item is None:
        return None
    try:
        with samples.without_saving():
            samples.make_record(context(rights_of_kind(item)), item, by_maker=True)
    except ActionNotFound as error:
        return f"New is not offered to the kit's person: {error}"
    except (samples.NoSample, samples.NotOffered) as error:
        return str(error)
    except Exception as error:  # a sample that reads what was saved
        return f"only a run can tell: {type(error).__name__}: {error}"[:200]
    return ""


def removal_unjudged(found: Any) -> str:
    """Why removing the other record of ``found`` has no case; empty where it
    has one."""
    target = _resource_or_none(found.target)
    if target is not None and target.model.__table__.fullname in _KEPT:
        return "a trigger never lets the other record go"
    source = _resource_or_none(found.source)
    if source is None or _optional(source, found.column):
        return ""
    table = source.model.__table__
    if found.column in table.columns and len(_said_by_keys(table, found.column)) > 1:
        return "its keys say two things about removing the other"
    return ""


def _given_on_create(item: Any, column: str) -> bool:
    try:
        create = item.kind.declared.spec.action("create")
    except KeyError:
        return False
    return column in {f.name for f in create.fields}


@dataclass(frozen=True)
class Scene:
    """One relationship of the module's, played on made-up records.

    ``start`` makes what it needs. ``happen`` does the thing once under a key.
    ``effects`` reads what the other side holds now (comparable). ``breaks``
    makes the other side refuse or fail for the block. ``deliver`` runs what is
    sent later (nothing for a thing done in the same save). ``kept`` says the
    sender's own record was saved. ``off`` turns the other module off for the
    block; only what can be off has it.
    """

    start: Callable[[World], Any]
    happen: Callable[[World, Any, str], Any]
    effects: Callable[[World, Any], Any]
    breaks: Callable[[], AbstractContextManager[Any]]
    deliver: Callable[[World, Any], None] = lambda world, state: None
    kept: Callable[[World, Any], bool] = lambda world, state: True
    off: Callable[[], AbstractContextManager[Any]] | None = None


_SCENES: dict[str, Scene] = {}


def add_scene(relationship_id: str, scene: Scene) -> None:
    _SCENES[relationship_id] = scene


#: ``build(off)``: the application's record registry with those modules off.
_RECORD_BUILDS: list[Callable[[frozenset[str]], Any]] = []


def use_records(build: Callable[[frozenset[str]], Any]) -> None:
    _RECORD_BUILDS[:] = [build]


@dataclass(frozen=True)
class _Name:
    type: str
    source: str
    column: str
    target: str


def _name(relationship_id: str) -> _Name:
    kind, _, rest = relationship_id.partition(":")
    source, _, target = rest.partition(">")
    if kind == "extension":
        # ``module.kind.<column>``; an entry's own name may hold dots
        module, _, after = source.partition(".")
        part, _, column = after.partition(".")
        source = f"{module}.{part}" if module and part else ""
    else:
        source, _, column = source.rpartition(".")
    assert kind and source and column and target, f"not a name: {relationship_id}"
    return _Name(kind, source, column, target)


def _resource(dotted: str) -> Any:
    found = samples.resource_of_kind(dotted.rpartition(".")[2])
    if found is None:
        raise samples.NoSample(f"{dotted}: no resource to make a sample with")
    return found


def _resource_or_none(dotted: str) -> Any:
    return samples.resource_of_kind(dotted.rpartition(".")[2])


def _key() -> str:
    return f"kit:{uuid.uuid4().hex}"


# -- from the definitions ---------------------------------------------------
#: The world the last case ran in: where a counter-proof finds the database.
_WORLDS: list[World] = []
#: Set while a counter-proof's transaction is open: contexts are made on it.
_UNDONE: list[Callable[[UUID, frozenset[str]], AbstractContextManager[Any]]] = []


def _context(
    world: World, organisation: UUID, rights: frozenset[str]
) -> AbstractContextManager[Any]:
    _WORLDS[:] = [world]
    if _UNDONE:
        return _UNDONE[0](organisation, rights)
    return world.context(organisation, rights)


_KEYS_OF = sa.text(
    "SELECT c.conname FROM pg_constraint c "
    "WHERE c.conrelid = to_regclass(:table) AND c.contype = 'f' AND EXISTS ("
    "SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.conrelid "
    "AND a.attnum = ANY(c.conkey) AND a.attname = :column)"
)


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _qualified(table: sa.Table) -> str:
    parts = (table.schema, table.name)
    return ".".join(_quoted(p) for p in parts if p)


def _keys(db: Any, table: sa.Table, column: str) -> frozenset[str]:
    """The database's keys that hold ``column``, read from the database."""
    said = {"table": _qualified(table), "column": column}
    return frozenset(row[0] for row in db.execute(_KEYS_OF, said))


def _owner_url(world: World) -> Any:
    assert _OWNER, "no owner of the server given (use_owner)"
    with world.context(world.organisation, frozenset()) as ctx:
        database = ctx.db.get_bind().url.database or ""
    assert database.startswith(CLONE_PREFIX), (
        f"{database!r} is no throwaway test database ({CLONE_PREFIX}...): "
        "no key is taken from it"
    )
    return make_url(_OWNER[0]).set(database=database)


@contextmanager
def _key_dropped(table: sa.Table, column: str) -> Iterator[None]:
    """The column's keys are gone, for contexts of one transaction that is
    rolled back. Anything that opened another connection here would wait."""
    assert _WORLDS, "a counter-proof runs after its case"
    engine = sa.create_engine(_owner_url(_WORLDS[0]), poolclass=NullPool)
    person = str(uuid.uuid4())
    try:
        with engine.connect() as connection:
            outer = connection.begin()
            try:
                for name in sorted(_keys(connection, table, column)):
                    connection.exec_driver_sql(
                        f"ALTER TABLE {_qualified(table)} "
                        f"DROP CONSTRAINT {_quoted(name)}"
                    )
                connection.exec_driver_sql("SET LOCAL ROLE app_user")

                @contextmanager
                def opened(organisation: UUID, rights: frozenset[str]) -> Iterator[Any]:
                    with Session(
                        bind=connection, join_transaction_mode="create_savepoint"
                    ) as db:
                        db.execute(
                            sa.text(
                                "SELECT set_config('app.current_tenant', :t, true)"
                            ),
                            {"t": str(organisation)},
                        )
                        actor = Actor(engine, organisation, person, frozenset(rights))
                        actor.sign_in(db)
                        yield actor.context(db)
                        db.commit()

                with (
                    planted(sys.modules[__name__], "_UNDONE", [opened]),
                    planted(sys.modules[__name__], "_HELD", [connection]),
                ):
                    yield
            finally:
                outer.rollback()
    finally:
        engine.dispose()


def _names_column(error: BaseException, column: str, keys: frozenset[str]) -> bool:
    """Whether the refusal, or what it was made from, is about ``column``. A
    value that was sent and is said to be missing is not."""
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, FieldErrors):
            found = seen.errors.get(column)
            return found is not None and found.word != FIELD_ERROR_WORDS["required"]
        if isinstance(seen, IntegrityError):
            said = getattr(seen.orig, "diag", None)
            return getattr(said, "constraint_name", None) in keys
        seen = seen.__cause__ or seen.__context__
    return False


def _refuses_target(name: _Name, what: str) -> Callable[[World], None]:
    def run(world: World) -> None:
        item = _resource(name.source)
        rights = rights_of_kind(item)
        value = str(uuid.uuid4())
        if what == "another organisation's":
            above = _resource(name.target)
            with _context(
                world, world.other_organisation, rights_of_kind(above)
            ) as ctx:
                value = samples.make_record(ctx, above, by_maker=True)
        with _context(world, world.organisation, rights) as ctx:
            # the outside system stays stood in for: without it the send is
            # refused for that, and the counter-proof would prove nothing
            with samples.around(item):
                values = samples.values_for(
                    ctx, item, given={name.column: value}, by_maker=True
                )
                keys = _keys(ctx.db, item.model.__table__, name.column)
                try:
                    send(
                        samples._with_actor(ctx),
                        item,
                        "create",
                        None,
                        values,
                        None,
                        key=_key(),
                    )
                except (*REFUSALS, IntegrityError) as error:
                    assert _names_column(
                        error, name.column, keys
                    ), f"refused, but not for {name.column}: {error!r}"
                    return
        raise AssertionError(f"a target that is {what} was taken")

    return run


def _takes_anything(name: _Name) -> Callable[[], AbstractContextManager[None]]:
    """The key is dropped and every check of the save says yes; the record is
    still sent."""

    @contextmanager
    def plant() -> Iterator[None]:
        item = _resource(name.source)
        check = lists._check_field

        def takes(ctx: Any, field: Any, value: str, records: Any) -> Any:
            if field.name == name.column and value:
                return value, None
            return check(ctx, field, value, records)

        def named(links: Any, ctx: Any, values: Sequence[str]) -> Any:
            return [(value, value) for value in values]

        with (
            _key_dropped(item.model.__table__, name.column),
            _sees_everything(),
            planted(lists, "_check_field", takes),
            planted(doctype_resource._Links, "named", named),
            planted(Lifecycle, "lines_open", lambda *args: True),
        ):
            yield

    return plant


#: The connection of an open counter-proof: the owner works on it, a second
#: one would wait on the first.
_HELD: list[Any] = []


@contextmanager
def _as_owner(world: World, organisation: UUID) -> Iterator[Any]:
    """The server's owner, in a transaction that is always undone: what answers
    a removal is the key, never a right somebody lacks."""

    def ready(connection: Any) -> None:
        connection.execute(
            sa.text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(organisation)},
        )
        # a key checked at commit would never be asked: nothing is committed
        connection.exec_driver_sql("SET CONSTRAINTS ALL IMMEDIATE")

    if _HELD:
        step = _HELD[0].begin_nested()
        try:
            _HELD[0].exec_driver_sql("RESET ROLE")
            ready(_HELD[0])
            yield _HELD[0]
        finally:
            step.rollback()
        return
    engine = sa.create_engine(_owner_url(world), poolclass=NullPool)
    try:
        with engine.connect() as connection:
            outer = connection.begin()
            try:
                ready(connection)
                yield connection
            finally:
                outer.rollback()
    finally:
        engine.dispose()


def _delete(connection: Any, table: sa.Table, record_id: str) -> None:
    connection.execute(sa.delete(table).where(table.c.id == UUID(record_id)))


def _optional(item: Any, column: str) -> bool:
    found = item.model.__table__.columns.get(column)
    said = None if found is None else field_of(found)
    return said is not None and bool(said.of)


def declared_deletion(table: sa.Table, column: str) -> str:
    """What the column declares of removing what it names: ``used-stays``,
    ``goes-with-it`` or ``emptied``. The same reading as the relationship's
    contract; where its keys say two things, nothing is declared and the record
    is expected to stay."""
    said = field_of(table.columns[column])
    if said is not None and said.of:
        return "used-stays"
    found = _said_by_keys(table, column)
    return found.pop() if len(found) == 1 else "used-stays"


def _said_by_keys(table: sa.Table, column: str) -> set[str]:
    words = {"CASCADE": "goes-with-it", "SET NULL": "emptied"}
    return {
        words.get((key.ondelete or "NO ACTION").upper(), "used-stays")
        for key in table.foreign_key_constraints
        if column in key.column_keys and column != "tenant_id"
    }


def _used_target_stays(name: _Name) -> Callable[[World], None]:
    def run(world: World) -> None:
        item, above = _resource(name.source), _resource(name.target)
        table = item.model.__table__
        rights = rights_of_kind(item) | rights_of_kind(above)
        with _context(world, world.organisation, rights) as ctx:
            target = samples.make_record(ctx, above, by_maker=True)
            samples.make_record(ctx, item, given={name.column: target}, by_maker=True)
        if _optional(item, name.column):
            _kept_by_kernel(world, rights, table, above.model, target)
            return
        with _as_owner(world, world.organisation) as connection:
            keys = _keys(connection, table, name.column)
            try:
                _delete(connection, above.model.__table__, target)
            except IntegrityError as error:
                assert _names_column(
                    error, name.column, keys
                ), f"kept, but not by the key of {name.column}: {error!r}"
                return
        raise AssertionError("a record in use can be removed")

    return run


def _kept_by_kernel(
    world: World, rights: frozenset[str], table: sa.Table, model: Any, target: str
) -> None:
    """An optional reference has no database key: the kernel refuses the removal
    in the session."""
    with _context(world, world.organisation, rights) as ctx:
        step = ctx.db.begin_nested()
        try:
            row = ctx.db.get(model, UUID(target))
            ctx.db.delete(row)
            ctx.db.flush()
        except ConflictError as error:
            step.rollback()
            assert error.code == "used", f"kept, but not as a used record: {error!r}"
            row = ctx.db.get(model, UUID(target))
            assert table.name in doctype.referrers(
                ctx.db, row
            ), f"kept, but not for {table.name}"
            return
        step.rollback()
    raise AssertionError("a record in use can be removed")


def _used_goes(name: _Name, emptied: bool) -> Callable[[World], None]:
    """The other record is removed, and the one that names it goes too, or
    stays with the link empty."""

    def run(world: World) -> None:
        item, above = _resource(name.source), _resource(name.target)
        table = item.model.__table__
        rights = rights_of_kind(item) | rights_of_kind(above)
        with _context(world, world.organisation, rights) as ctx:
            target = samples.make_record(ctx, above, by_maker=True)
            made = samples.make_record(
                ctx, item, given={name.column: target}, by_maker=True
            )
        with _as_owner(world, world.organisation) as connection:
            _delete(connection, above.model.__table__, target)
            row = connection.execute(
                sa.select(table.c[name.column]).where(table.c.id == UUID(made))
            ).first()
        if emptied:
            assert row is not None and row[0] is None, "the link was not emptied"
        else:
            assert row is None, "the record did not go with the other"

    return run


def _removal_cases(relationship_id: str, name: _Name) -> list[Case]:
    """None where no removal can be judged (`removal_unjudged`)."""
    if removal_unjudged(name):
        return []
    item = _resource_or_none(name.source)
    declared = "used-stays"
    if item is not None and name.column in item.model.__table__.columns:
        declared = declared_deletion(item.model.__table__, name.column)
    run = (
        _used_target_stays(name)
        if declared == "used-stays"
        else _used_goes(name, declared == "emptied")
    )
    return [Case(f"{relationship_id}:{declared}", run, _unprotected(name))]


def _unprotected(name: _Name) -> Callable[[], AbstractContextManager[None]]:
    """What holds, takes or empties is gone; the removal is still made."""

    @contextmanager
    def plant() -> Iterator[None]:
        item = _resource(name.source)
        if _optional(item, name.column):
            with planted(doctype, "referrers", lambda *args: ()):
                yield
        else:
            with _key_dropped(item.model.__table__, name.column):
                yield

    return plant


def _listed_by_target(name: _Name) -> Callable[[World], None]:
    """The other side's list, asked for one record, shows only that record's."""

    def run(world: World) -> None:
        item, above = _resource(name.source), _resource(name.target)
        rights = rights_of_kind(item) | rights_of_kind(above)
        with world.context(world.organisation, rights) as ctx:
            targets = [samples.make_record(ctx, above, by_maker=True) for _ in range(2)]
            made = [
                samples.make_record(
                    ctx, item, given={name.column: target}, by_maker=True
                )
                for target in targets
            ]
        with world.context(world.organisation, rights) as ctx:
            found = _filtered(ctx, item, name.column, targets[0])
        assert found == {made[0]}, "the related list is not that record's"

    return run


def _filtered(ctx: Any, item: Any, column: str, value: str) -> set[str]:
    reader = item.kind.declared.spec.reader
    return set(reader.ids(ctx, _query(filters={column: value}), limit=1000))


@contextmanager
def _filters_nothing() -> Iterator[None]:
    def everything(ctx: Any, item: Any, column: str, value: str) -> set[str]:
        reader = item.kind.declared.spec.reader
        return set(reader.ids(ctx, _query(), limit=1000))

    with planted(sys.modules[__name__], "_filtered", everything):
        yield


def _block_of(name: _Name) -> tuple[Any, Any]:
    """The owner's resource and the block the source kind adds to it."""
    owner = _resource(name.target)
    code = name.source.rpartition(".")[2]
    found = next((b for b in blocks_of(owner) if b.model.__kind__.code == code), None)
    if found is None:
        raise samples.NoSample(f"{name.source}: no block on {name.target}")
    return owner, found


def _block_values(ctx: Any, block: Any, n: int) -> dict[str, str]:
    columns = block.model.__table__.columns
    return {
        field: samples._value(columns[field], n, samples.day_of(ctx))
        for field in block.fields
        if field in columns
    }


def _save_added(ctx: Any, block: Any, record_id: str, values: dict) -> None:
    _, current = block_row(ctx, block, UUID(record_id))
    save_block(ctx, block, UUID(record_id), values, current)


def _added_rows(ctx: Any, block: Any, record_id: str) -> int:
    """A block's row has the id of the record it adds to."""
    table = block.model.__table__
    return ctx.db.scalar(
        sa.select(sa.func.count()).where(table.c.id == UUID(record_id))
    )


def _extension_cases(relationship_id: str, name: _Name) -> list[Case]:
    def made(world: World) -> tuple[Any, Any, str, Any]:
        owner, block = _block_of(name)
        said = block.model.__kind__
        rights = rights_of_kind(owner) | {said.read, said.change}
        with world.context(world.organisation, rights) as ctx:
            made_id = samples.make_record(ctx, owner, by_maker=True)
            return owner, block, made_id, rights

    def refuses(world: World) -> None:
        _, block, record_id, rights = made(world)
        with world.context(world.organisation, rights) as ctx:
            try:
                _save_added(ctx, block, record_id, {"no_such_field": "x"})
            except (FieldErrors, *REFUSALS):
                return
        raise AssertionError("the block took a field it doesn't have")

    def one_per_record(world: World) -> None:
        _, block, record_id, rights = made(world)
        for n in (1, 2):
            with world.context(world.organisation, rights) as ctx:
                _save_added(ctx, block, record_id, _block_values(ctx, block, n))
        with world.context(world.organisation, rights) as ctx:
            assert _added_rows(ctx, block, record_id) == 1, "not one per record"

    @contextmanager
    def takes_any_field() -> Iterator[None]:
        real = save_block

        def unheeding(
            ctx: Any, block: Any, record_id: UUID, given: Any, version: str | None
        ) -> bool:
            known = {k: v for k, v in given.items() if k in block.fields}
            return real(ctx, block, record_id, known, version)

        with planted(sys.modules[__name__], "save_block", unheeding):
            yield

    @contextmanager
    def keeps_two() -> Iterator[None]:
        with planted(sys.modules[__name__], "_added_rows", lambda *args: 2):
            yield

    return [
        Case(f"{relationship_id}:refusal", refuses, takes_any_field),
        Case(f"{relationship_id}:one-per-record", one_per_record, keeps_two),
    ]


def _definition_cases(relationship_id: str, name: _Name) -> list[Case]:
    if name.type == "extension":
        return _extension_cases(relationship_id, name)
    if name.type == "shared":
        return _removal_cases(relationship_id, name)
    if name.type == "related":
        return [
            Case(f"{relationship_id}:list", _listed_by_target(name), _filters_nothing)
        ]
    return [
        Case(
            f"{relationship_id}:unknown",
            _refuses_target(name, "unknown"),
            _takes_anything(name),
        ),
        Case(
            f"{relationship_id}:other-company",
            _refuses_target(name, "another organisation's"),
            _takes_anything(name),
        ),
        *_removal_cases(relationship_id, name),
    ]


# -- from the manifests -------------------------------------------------------
def _buttons_of(off: frozenset[str], of: str) -> set[tuple[str, str]]:
    assert _RECORD_BUILDS, "no record registry given (use_records)"
    return {(o, b.key) for o, b in _RECORD_BUILDS[0](off).buttons_for(of)}


def _button_cases(relationship_id: str, name: _Name) -> list[Case]:
    """Listed on the record while its module is on, gone while off. That a page
    hides it from one without its right is one function of the pages, not of
    each button."""
    owner = name.source.partition(".")[0]
    button = (owner, name.column)

    def listed(world: World) -> None:
        assert button in _buttons_of(frozenset(), name.target), "not listed"

    def gone(world: World) -> None:
        found = _buttons_of(frozenset({owner}), name.target)
        assert button not in found, "listed with its module off"

    @contextmanager
    def lists_none() -> Iterator[None]:
        with planted(sys.modules[__name__], "_buttons_of", lambda off, of: set()):
            yield

    @contextmanager
    def stays_listed() -> Iterator[None]:
        real = _buttons_of
        with planted(
            sys.modules[__name__],
            "_buttons_of",
            lambda off, of: real(frozenset(), of),
        ):
            yield

    return [
        Case(f"{relationship_id}:listed", listed, lists_none),
        Case(f"{relationship_id}:declared-off", gone, stays_listed),
    ]


def _in_force(manifests: Any, point: str, off: frozenset[str]) -> tuple[Any, ...]:
    return ContributionRegistry(manifests).entries(point, off)


def _contributed(manifests: Any, name: _Name) -> list[Any]:
    owner = name.source.partition(".")[0]
    keys = {p.name: p.key for m in manifests for p in m.extension_points}
    return [
        c.entry
        for m in manifests
        if m.code == owner
        for c in m.contributions
        if c.point == name.target
        and entry_name(c.entry, keys.get(c.point, "code")) == name.column
    ]


def _data_of(manifests: Any, code: str, off: frozenset[str]) -> Any:
    found = ContributionRegistry(manifests).datasets(off)
    return next((d for d in found if d.code == code), None)


def _point_of(manifests: Any, name: str) -> Any:
    found = (p for m in manifests for p in getattr(m, "extension_points", ()))
    return next((p for p in found if p.name == name), None)


def _asked_while_off(manifests: Any, point: str) -> bool:
    """A point that is asked also while its giver is switched off."""
    said = _point_of(manifests, point)
    return said is not None and said.absent is Absence.STILL_ASKED


def _works_while_off(relationship_id: str, name: _Name, manifests: Any) -> bool:
    """What a module does on purpose while it is switched off is no fault: a
    guard that is still asked, a handler declared ``even_off``."""
    for manifest in manifests:
        for handler in getattr(manifest, "event_handlers", ()):
            said = f"event:{manifest.code}.handler.{handler.name}"
            if f"{said}>{handler.event_type}" == relationship_id:
                return bool(handler.even_off)
    return _asked_while_off(manifests, name.target)


def _while_on(
    relationship_id: str,
    name: _Name,
    manifests: Any,
    held: Callable[..., Any],
    stays: bool = False,
) -> list[Case]:
    """``held(off)``: whether the thing is there with those modules off."""
    owner = name.source.partition(".")[0]

    def there(world: World) -> None:
        assert held(frozenset()), "not in force with its module on"

    def gone(world: World) -> None:
        assert not held(frozenset({owner})), "in force with its module off"

    def still(world: World) -> None:
        assert held(frozenset({owner})), "not asked with its module off"

    @contextmanager
    def never_asked_off() -> Iterator[None]:
        def running(found: Any, point: str, off: frozenset[str]) -> Any:
            return ContributionRegistry(found).running_entries(point, off)

        with planted(sys.modules[__name__], "_in_force", running):
            yield

    @contextmanager
    def never_there() -> Iterator[None]:
        with (
            planted(sys.modules[__name__], "_in_force", lambda *a: ()),
            planted(sys.modules[__name__], "_data_of", lambda *a: None),
        ):
            yield

    @contextmanager
    def never_off() -> Iterator[None]:
        force, data = _in_force, _data_of
        with (
            planted(
                sys.modules[__name__],
                "_in_force",
                lambda m, point, off: force(m, point, frozenset()),
            ),
            planted(
                sys.modules[__name__],
                "_data_of",
                lambda m, code, off: data(m, code, frozenset()),
            ),
        ):
            yield

    on = Case(f"{relationship_id}:declared-on", there, never_there)
    if stays:
        asked = Case(f"{relationship_id}:declared-still-asked", still, never_asked_off)
        return [on, asked]
    return [on, Case(f"{relationship_id}:declared-off", gone, never_off)]


def _contribution_cases(
    relationship_id: str, name: _Name, manifests: Any
) -> list[Case]:
    entries = _contributed(manifests, name)
    assert entries, f"{relationship_id}: no such contribution (manifests=)"

    point = _point_of(manifests, name.target)
    key = "code" if point is None else point.key
    stays = _asked_while_off(manifests, name.target)

    def held(off: frozenset[str]) -> bool:
        found = _in_force(manifests, name.target, off)
        if stays:  # a switched-off module's guard is handed over wrapped
            names = {entry_name(f, key) for f in found}
            return all(entry_name(e, key) in names for e in entries)
        return all(any(e is f for f in found) for e in entries)

    out = _while_on(relationship_id, name, manifests, held, stays)
    reports = [e for e in entries if isinstance(e, ReportDefinition)]
    if not reports:
        return out + _shown_cases(relationship_id, name, stays)

    def reads(world: World) -> None:
        for report in reports:
            shape = report.shape
            data = _data_of(manifests, shape.dataset, frozenset())
            assert data is not None, f"no data {shape.dataset}"
            named = {
                *shape.filters,
                *shape.group_by,
                *shape.columns,
                *(t.column for t in shape.totals),
                *([shape.by_date] if shape.by_date else []),
            }
            known = {c.name for c in (*data.columns, *data.filters)}
            assert named <= known, f"no such field: {sorted(named - known)}"

    @contextmanager
    def no_data() -> Iterator[None]:
        with planted(sys.modules[__name__], "_data_of", lambda *a: None):
            yield

    return [*out, Case(f"{relationship_id}:fields", reads, no_data)]


def _added_field_cases(relationship_id: str, name: _Name, manifests: Any) -> list[Case]:
    owner = name.source.partition(".")[0]
    fields = {
        f.column.name
        for m in manifests
        if m.code == owner
        for added in m.added_fields
        if added.dataset == name.target and added.model.__tablename__ == name.column
        for f in added.fields
    }
    assert fields, f"{relationship_id}: no such added fields (manifests=)"

    def held(off: frozenset[str]) -> bool:
        data = _data_of(manifests, name.target, off)
        return data is not None and fields <= {c.name for c in data.columns}

    return _while_on(relationship_id, name, manifests, held)


# -- shown by the module ------------------------------------------------------
def _refusal(scene: Scene, later: bool) -> Callable[[World], None]:
    def run(world: World) -> None:
        state = scene.start(world)
        before = scene.effects(world, state)
        with scene.breaks():
            if later:
                # the sender is never stopped, and nothing is done yet
                scene.happen(world, state, _key())
                scene.deliver(world, state)
                assert scene.kept(world, state), "the sender's record was not saved"
            else:
                try:
                    scene.happen(world, state, _key())
                except REFUSALS:
                    pass
                else:
                    raise AssertionError("not refused")
            assert scene.effects(world, state) == before, "something was done"
        if later:
            scene.deliver(world, state)
            assert scene.effects(world, state) != before, "not tried again"

    return run


def _repeat(scene: Scene) -> Callable[[World], None]:
    def run(world: World) -> None:
        state = scene.start(world)
        before = scene.effects(world, state)
        key = _key()
        first = scene.happen(world, state, key)
        scene.deliver(world, state)
        once = scene.effects(world, state)
        assert once != before, "it did nothing: nothing is proven"
        again = scene.happen(world, state, _again_key(key))
        scene.deliver(world, state)
        assert again == first, "the same request got another answer"
        assert scene.effects(world, state) == once, "done twice"

    return run


def _switched_off(scene: Scene, off: bool) -> Callable[[World], None]:
    def run(world: World) -> None:
        state = scene.start(world)
        before = scene.effects(world, state)
        assert scene.off is not None
        with scene.off() if off else nullcontext():
            try:
                scene.happen(world, state, _key())
            except REFUSALS:
                pass  # an action that isn't offered
            scene.deliver(world, state)
            assert scene.effects(world, state) == before, "done with the module off"

    return run


def _shown_cases(
    relationship_id: str, name: _Name, works_while_off: bool = False
) -> list[Case]:
    scene = _SCENES.get(relationship_id)
    if scene is None:

        def missing(world: World) -> None:
            raise AssertionError(f"{relationship_id}: no scene")

        return [Case(f"{relationship_id}:scene", missing, nullcontext)]
    later = name.type in ("event", "application")
    out = [
        Case(
            f"{relationship_id}:refusal",
            _refusal(scene, later),
            _breaks_nothing(scene),
        )
    ]
    out.append(Case(f"{relationship_id}:repeat", _repeat(scene), _new_key_each_time))
    if name.target == "kernel.ledger":
        return out  # the kernel's books are never off
    if works_while_off:
        return out  # on purpose: nothing to hold against it
    if scene.off is None:

        def not_shown(world: World) -> None:
            raise AssertionError(f"{relationship_id}: the scene says no `off`")

        out.append(Case(f"{relationship_id}:off", not_shown, nullcontext))
    else:
        out.append(
            Case(
                f"{relationship_id}:off",
                _switched_off(scene, True),
                _stays_on(scene),
            )
        )
    return out


def _breaks_nothing(scene: Scene) -> Callable[[], AbstractContextManager[None]]:
    @contextmanager
    def plant() -> Iterator[None]:
        with planted_field(scene, "breaks", nullcontext):
            yield

    return plant


def _stays_on(scene: Scene) -> Callable[[], AbstractContextManager[None]]:
    @contextmanager
    def plant() -> Iterator[None]:
        with planted_field(scene, "off", nullcontext):
            yield

    return plant


@contextmanager
def planted_field(scene: Scene, name: str, replacement: Any) -> Iterator[None]:
    """`planted` for a frozen scene."""
    held = getattr(scene, name)
    object.__setattr__(scene, name, replacement)
    try:
        yield
    finally:
        object.__setattr__(scene, name, held)


@contextmanager
def _new_key_each_time() -> Iterator[None]:
    """The second request is a new one, so it is done again."""
    with planted(sys.modules[__name__], "_again_key", lambda key: _key()):
        yield


def _again_key(key: str) -> str:
    return key


def relationship_cases(
    relationship_id: str, manifests: Sequence[Any] = ()
) -> list[Case]:
    """The cases of one relationship of the register; none for a shared one
    whose removal can't be judged (`removal_unjudged`)."""
    name = _name(relationship_id)
    if name.type == "extension" and name.column != "id":
        if name.target == "kernel.ledger":
            return _shown_cases(relationship_id, name)
        part = name.source.rpartition(".")[2]
        if part == "button":
            return _button_cases(relationship_id, name)
        if part == "check":
            return _contribution_cases(relationship_id, name, manifests)
        if part == "fields":
            return _added_field_cases(relationship_id, name, manifests)
    if name.type == "related" and name.column.startswith("panel_"):
        return _shown_cases(relationship_id, name)
    if name.type in FROM_DEFINITION:
        return _definition_cases(relationship_id, name)
    assert name.type in SHOWN, f"{relationship_id}: an unknown type has no cases"
    off_too = _works_while_off(relationship_id, name, manifests)
    return _shown_cases(relationship_id, name, off_too)


__all__ = [
    "FROM_DEFINITION",
    "PROVES",
    "SHOWN",
    "Scene",
    "add_scene",
    "assert_relationship_case",
    "before_drop",
    "cannot_start",
    "cannot_start_from",
    "declared_deletion",
    "never_removed",
    "proves",
    "relationship_cases",
    "removal_unjudged",
    "run_before_drop",
    "shape_of",
    "use_owner",
    "use_records",
]
