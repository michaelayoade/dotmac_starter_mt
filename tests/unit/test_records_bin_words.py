"""What the recycle bin says it does with a handler, and who may bring back or
remove. Written new, not run."""

from __future__ import annotations

import ast
import inspect
import uuid
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from dotmac_kernel import deps, point_calls
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.db import get_db
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.recycle_bin import RecordTypeSpec, RemovalBlocked, RestoreConflict
from dotmac_kernel.relationships import relationships
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_deps import require_web_party
from dotmac_records import bin as recycle
from dotmac_records import web
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.example.assembly import assembly
from scripts.relationship_contract import BY_HAND, LISTED, Declared, contract

POINT = recycle.RECORD_TYPE_POINT


# -- the words are the calls the code makes -------------------------------


def _is_handler(node: ast.expr) -> bool:
    if isinstance(node, ast.Call):
        return isinstance(node.func, ast.Name) and node.func.id == "_handler"
    return isinstance(node, ast.Name) and node.id == "handler"


def test_the_words_are_exactly_the_calls_made_on_a_handler() -> None:
    tree = ast.parse(inspect.getsource(recycle))
    called = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and _is_handler(node.value)
    }
    assert called == {ask.attr for ask in recycle.RECORD_TYPES.asks or ()}
    # a handler handed on would be called where this can't see it
    handed_on = [
        arg
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for arg in (*node.args, *(k.value for k in node.keywords))
        if isinstance(arg, ast.Name) and arg.id == "handler"
    ]
    assert not handed_on


def test_only_one_place_loads_the_handler_a_spec_names() -> None:
    tree = ast.parse(inspect.getsource(recycle))
    readers = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute)
        and node.attr == "handler"
        and isinstance(node.value, ast.Name)
        and node.value.id == "spec"
    }
    assert readers == {"_handler"}


# -- what the kept handler does -------------------------------------------


class Handler:
    fault: Exception | None = None

    def restore(self, db, scope, entry_id):
        raise self.fault

    def remove(self, db, scope, entry_id):
        raise self.fault

    def parts(self, db, scope, record_id):
        db.execute(text("INSERT INTO probe (n) VALUES (1)"))
        return ()

    def find(self, db, scope, query):
        return ()


HANDLER = Handler()
SPEC = RecordTypeSpec(
    "binwords.thing", "Thing", f"{__name__}:HANDLER", (f"{__name__}:Handler",)
)


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> set:
    """This case's own list, so nothing made up here is left in the program's."""
    found: set = set()
    monkeypatch.setattr(point_calls, "_listed", found)
    return found


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE probe (n integer)"))
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.mark.parametrize(
    ("call", "fault"),
    [
        ("restore", RestoreConflict(reason="taken")),
        ("remove", RemovalBlocked("still needed")),
    ],
)
def test_a_no_passes_on_and_marks_nothing(seen, db, call, fault) -> None:
    HANDLER.fault = fault
    kept = recycle._handler(SPEC)
    with pytest.raises(type(fault)) as raised:
        getattr(kept, call)(db, TenantScope(uuid.uuid4()), uuid.uuid4())
    assert raised.value is fault
    assert not db.info.get(point_calls._MARKS)
    assert not seen


def test_another_fault_passes_on_unchanged(seen, db) -> None:
    fault = HANDLER.fault = RuntimeError("broke")
    with pytest.raises(RuntimeError) as raised:
        recycle._handler(SPEC).restore(db, TenantScope(uuid.uuid4()), uuid.uuid4())
    assert raised.value is fault


def test_a_write_in_parts_and_a_call_nobody_named_are_listed(seen, db) -> None:
    kept = recycle._handler(SPEC)
    kept.parts(db, TenantScope(uuid.uuid4()), uuid.uuid4())
    kept.find(db, TenantScope(uuid.uuid4()), None)
    assert seen == {(POINT, "parts", "write"), (POINT, "find", "unnamed")}


# -- what the register then says ------------------------------------------


def test_the_bin_s_four_links_are_answered() -> None:
    modules = ModuleRegistry._with_links(
        [
            m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
            for m in assembly.modules
        ]
    )
    declared = Declared(modules)
    said = {
        row.id: contract(row, declared)
        for row in relationships(SimpleNamespace(modules=modules))
        if row.target == POINT and row.sort == "entry"
    }
    assert len(said) == 4
    for answers in said.values():
        assert answers["read"] == (
            f"{BY_HAND}records.bin.read, the right of records.bin_entry"
        )
        assert answers["visibility"] == f"{BY_HAND}through records.bin_entry"
        assert answers["write"] == (
            f"{LISTED}nothing; what the entry writes is in the asker's save"
        )
        assert answers["transaction"] == f"{LISTED}in the asker's save"
        assert answers["after_fault"] == f"{LISTED}nothing is saved"


# -- who may bring back and remove for good -------------------------------


@pytest.mark.parametrize(
    ("method", "path", "right"),
    [
        ("post", "/bin/{}/restore", web.RESTORE),
        ("get", "/bin/{}/remove", web.REMOVE),
        ("post", "/bin/{}/remove", web.REMOVE),
    ],
)
@pytest.mark.parametrize("may_read", [False, True])
def test_a_press_without_the_read_right_draws_no_list(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    right: str,
    may_read: bool,
) -> None:
    held = {right, web.READ} if may_read else {right}
    drawn: list[str] = []

    def refused(*_: object, **__: object) -> None:
        raise recycle.BinNotFound("that item is no longer in the bin")

    def listed(*_: object, **__: object) -> HTMLResponse:
        drawn.append("list")
        return HTMLResponse("list")

    def form(*_: object, **__: object) -> HTMLResponse:
        drawn.append("form")
        return HTMLResponse("form")

    entry = SimpleNamespace(id=uuid.uuid4(), record_type="x.y", item_count=1)
    monkeypatch.setattr(
        deps,
        "authorize_party",
        stand_in(deps.authorize_party, lambda *a, code, **k: code in held),
    )
    monkeypatch.setattr(recycle, "restore_entry", refused)
    monkeypatch.setattr(recycle, "remove_now", refused)
    monkeypatch.setattr(recycle, "get_entry", lambda *a, **k: entry)
    monkeypatch.setattr(recycle, "record_types", dict)
    monkeypatch.setattr(web, "_list_page", listed)
    monkeypatch.setattr(web, "render", form)

    app = FastAPI()
    app.include_router(web.router)
    person = SimpleNamespace(id=uuid.uuid4())

    @app.middleware("http")
    async def _tenant(request, call_next):
        request.state.tenant = SimpleNamespace(id=uuid.uuid4())
        return await call_next(request)

    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[require_web_party] = lambda: person

    answer = TestClient(app).request(method, path.format(entry.id))

    if may_read:
        assert answer.status_code == 200 and drawn
    else:
        assert answer.status_code == 403 and not drawn
