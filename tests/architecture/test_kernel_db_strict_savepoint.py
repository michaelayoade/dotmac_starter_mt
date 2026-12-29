"""`dotmac_kernel.db` under a strict database binding serves ONLY
`conflict_savepoint` (kernel a113, ADR-0066 amendment).

Before a113, importing `dotmac_kernel.db` after a strict
`bind_database_runtime(required=True)` raised, so the 31 modules that import
`conflict_savepoint` from it inside a function broke in every strictly bound
app (ERP v2, thin Sub) the first time such a function ran. Now the import
claims nothing and builds nothing, serves `conflict_savepoint`, and refuses
every other name; with no strict binding the module is exactly what it was.

Every behavioural test here runs in a FRESH interpreter (`-I`, kernel source
first on `sys.path`): what is under test is process-wide import state, and the
pytest process has already imported the kernel. The tests that exercise the
strict form fail without the change (their docstrings say which assertion
carries that). A few PIN old behaviour that must not change (reference first
then a strict bind refuses, an optional binding, the two unbound tests, the
catalogue); they pass before and after and are there to catch a regression in
the half that did not move.

The lock and the race are the security boundary: the reference import and a
strict bind contend for ONE lock and exactly one wins. Both orders and a
two-thread race are covered; a strict bind after the reference form loaded
still refuses, and a module that loaded in the strict form can never later
hand out an engine (also across `importlib.reload`).

The `dotmac_kernel.db` laziness that ADR-0066 rejected is NOT what this is, and
the two guards `test_kernel_imports_without_a_database.py` /
`test_packages_import_without_a_database.py` are untouched: with no strict
binding the import still builds the engines eagerly and still costs a DSN
(`test_unbound_*` below pins exactly that).
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from tests.tree_paths import isolated_python

ROOT = Path(__file__).resolve().parents[2]
KERNEL_SOURCE = ROOT / "packages" / "dotmac-kernel" / "src"
DB_PY = KERNEL_SOURCE / "dotmac_kernel" / "db.py"
PUBLIC_EXPORTS = KERNEL_SOURCE / "dotmac_kernel" / "public_exports.json"

# A documentation-range DSN with a recognisable password. It is placed in the
# environment of the strict probes, which must never parse, use or print it.
SENTINEL_PASSWORD = "SENTINEL-pw-7c1f"
SENTINEL_DSN = f"postgresql://app:{SENTINEL_PASSWORD}@db.example.invalid:5432/app"

_PRELUDE = f"""
import sys
sys.path.insert(0, {str(KERNEL_SOURCE)!r})
import os
import dotmac_kernel.session_runtime as sr
from dotmac_kernel.session_runtime import (
    DatabaseRuntime, RuntimeBindingError, bind_database_runtime,
)
from sqlalchemy import create_engine

PUBLIC = [
    "engine", "get_db", "get_platform_db", "platform_engine",
    "platform_session", "readonly_session", "resolver_session", "runtime",
    "serializable_session", "set_tenant", "tenant_scope", "tenant_session",
    "tenant_session_by_slug", "SessionLocal", "PlatformSessionLocal",
]

# Counters for "no engine, no pool, no runtime was built".
BUILT = {{"create_engine": 0, "from_urls": 0, "pool": 0, "engine": 0}}


def install_spies():
    import sqlalchemy
    import sqlalchemy.engine
    import sqlalchemy.pool.base as pool_base

    real_create = sr.create_engine

    def counting_create(*a, **k):
        BUILT["create_engine"] += 1
        return real_create(*a, **k)

    sr.create_engine = counting_create
    sqlalchemy.create_engine = counting_create
    sqlalchemy.engine.create_engine = counting_create

    real_from_urls = DatabaseRuntime.from_urls.__func__

    def counting_from_urls(cls, *a, **k):
        BUILT["from_urls"] += 1
        return real_from_urls(cls, *a, **k)

    DatabaseRuntime.from_urls = classmethod(counting_from_urls)

    # Count pools through `__new__`, not `__init__`: SQLAlchemy reads the
    # pool's `__init__` signature to decide which engine arguments are valid,
    # so wrapping it would reject `pool_pre_ping`.
    def counting_pool_new(cls, *a, **k):
        BUILT["pool"] += 1
        return object.__new__(cls)

    pool_base.Pool.__new__ = counting_pool_new


def nothing_built():
    assert not any(BUILT.values()), BUILT


def refuses(thunk, name):
    try:
        thunk()
    except RuntimeError as exc:
        text = str(exc)
        assert "REQUIRED" in text and "resolve_database_runtime" in text, text
        assert repr(name) in text, text
        return text
    raise AssertionError(f"{{name}} did not refuse")


def strict_bind():
    runtime = DatabaseRuntime(engine=create_engine("sqlite://"))
    bind_database_runtime(runtime, required=True)
    return runtime
"""


def _run(
    body: str, tmp_path: Path, *, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DATABASE_URL", "PLATFORM_DATABASE_URL", "PYTHONPATH"}
    }
    env.update(env_extra or {})
    program = _PRELUDE + textwrap.dedent(body)
    return subprocess.run(  # noqa: S603
        isolated_python(program),
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _ok(result: subprocess.CompletedProcess[str], marker: str) -> None:
    assert (
        result.returncode == 0
    ), f"probe failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert marker in result.stdout, result.stdout


# A made-up loopback PostgreSQL URL: the engine is built without connecting
# (SQLite rejects the pool arguments `from_urls` passes).
_REFERENCE_ENV = {
    "DATABASE_URL": "postgresql+psycopg://app:pw@127.0.0.1:5432/app_probe"
}


# ---------------------------------------------------------------------------
# Strict first: the savepoint is served, everything else refuses.
# ---------------------------------------------------------------------------


def test_strict_bind_first_then_conflict_savepoint_imports_and_is_the_public_object(
    tmp_path: Path,
) -> None:
    """Fails without the change: the import itself raised RuntimeError."""
    result = _run(
        """
        strict_bind()
        install_spies()
        from dotmac_kernel.db import conflict_savepoint
        import dotmac_kernel.db as db
        import dotmac_kernel.transactions as transactions
        assert conflict_savepoint is transactions.conflict_savepoint
        assert db.conflict_savepoint is transactions.conflict_savepoint
        assert "conflict_savepoint" in dir(db)
        print("PASS strict first: conflict_savepoint served, same public object")
        """,
        tmp_path,
    )
    _ok(result, "PASS strict first: conflict_savepoint served")


def test_strict_bind_first_every_other_name_refuses_by_every_route(
    tmp_path: Path,
) -> None:
    """Attribute, `from` import and star import all refuse with the strict
    message, for every other public name and both session factories.

    Fails without the change: the bare import raised before any name was
    asked for, so the refusal was never name-specific."""
    result = _run(
        """
        strict_bind()
        import dotmac_kernel.db as db
        for name in PUBLIC:
            refuses(lambda: getattr(db, name), name)
            refuses(lambda: exec(f"from dotmac_kernel.db import {name}", {}), name)
        refuses(lambda: exec("from dotmac_kernel.db import *", {}), "engine")
        # An asked-for name that is not one of ours stays an AttributeError,
        # dunders included, so hasattr/inspect/copy keep their meaning.
        for other in ("no_such_name", "__path__", "__wrapped__"):
            try:
                getattr(db, other)
            except AttributeError:
                pass
            else:
                raise AssertionError(other)
        assert not hasattr(db, "no_such_name")
        # __all__ is unchanged, so the public-export catalogue and star import
        # still describe the module.
        assert set(db.__all__) - {"conflict_savepoint"} <= set(PUBLIC)
        assert "conflict_savepoint" in db.__all__
        print("PASS strict first: every other name refuses")
        """,
        tmp_path,
    )
    _ok(result, "PASS strict first: every other name refuses")


def test_strict_import_builds_no_engine_no_pool_and_needs_no_database_url(
    tmp_path: Path,
) -> None:
    """No DATABASE_URL in the environment; nothing is constructed.

    Fails without the change: the import raised (and, on the reference path,
    `from_urls`/`create_engine` would have run)."""
    result = _run(
        """
        assert "DATABASE_URL" not in os.environ
        assert "PLATFORM_DATABASE_URL" not in os.environ
        strict_bind()
        install_spies()
        import dotmac_kernel.db as db
        from dotmac_kernel.db import conflict_savepoint
        refuses(lambda: db.runtime, "runtime")
        refuses(lambda: db.engine, "engine")
        nothing_built()
        # The strict form imported no configuration and no web framework
        # names; none of the reference-only attributes exist in its namespace.
        for name in PUBLIC:
            assert name not in vars(db), name
        assert sr._reference_claimed is False, "the strict form must claim nothing"
        print("PASS strict import: nothing built, nothing claimed, no DSN needed")
        """,
        tmp_path,
    )
    _ok(result, "PASS strict import: nothing built")


def test_refusal_text_never_carries_a_dsn(tmp_path: Path) -> None:
    result = _run(
        f"""
        assert {SENTINEL_PASSWORD!r} in os.environ["DATABASE_URL"]
        strict_bind()
        import dotmac_kernel.db as db
        for name in PUBLIC:
            text = refuses(lambda: getattr(db, name), name)
            assert {SENTINEL_PASSWORD!r} not in text
            assert "db.example.invalid" not in text
            assert "postgresql" not in text
        print("PASS refusal text carries no DSN")
        """,
        tmp_path,
        env_extra={
            "DATABASE_URL": SENTINEL_DSN,
            "PLATFORM_DATABASE_URL": SENTINEL_DSN,
        },
    )
    _ok(result, "PASS refusal text carries no DSN")
    assert SENTINEL_PASSWORD not in result.stdout + result.stderr


def test_a_module_loaded_strict_never_hands_out_an_engine_later_or_on_reload(
    tmp_path: Path,
) -> None:
    """The strict form is decided once. A reload re-runs the module body in the
    SAME namespace, so a reference-form execution's leftovers must be removed
    rather than left reachable behind the refusal.

    The reference form is loaded first, then the process-private claim state
    is reset and a strict binding sealed — the only way to make the reload see
    a strict binding over a namespace that already holds engines. Fails without
    the change: the reload raised, and the stale names stayed reachable."""
    result = _run(
        """
        import importlib
        import dotmac_kernel.db as db
        assert db.engine is db.runtime.engine
        stale_engine = db.engine
        sr._reference_claimed = False  # test-only: simulate a fresh claim state
        strict_bind()
        db = importlib.reload(db)
        imported = ["settings", "DatabaseRuntime", "Request", "Session", "Generator"]
        for name in PUBLIC + imported:
            assert name not in vars(db), name
        for name in PUBLIC:
            refuses(lambda: getattr(db, name), name)
        assert db.conflict_savepoint is __import__(
            "dotmac_kernel.transactions", fromlist=["x"]
        ).conflict_savepoint
        assert sr._reference_claimed is False
        # And a second strict-form reload stays strict.
        db = importlib.reload(db)
        refuses(lambda: db.engine, "engine")
        stale_engine.dispose()
        print("PASS reload: strict form never hands out an engine")
        """,
        tmp_path,
        env_extra=_REFERENCE_ENV,
    )
    _ok(result, "PASS reload: strict form never hands out an engine")


def test_strict_form_is_picklable_by_reference_for_the_served_name(
    tmp_path: Path,
) -> None:
    result = _run(
        """
        import pickle
        strict_bind()
        from dotmac_kernel.db import conflict_savepoint
        assert pickle.loads(pickle.dumps(conflict_savepoint)) is conflict_savepoint
        print("PASS strict form: served name pickles by reference")
        """,
        tmp_path,
    )
    _ok(result, "PASS strict form: served name pickles by reference")


# ---------------------------------------------------------------------------
# Reference first: a later strict bind still refuses.
# ---------------------------------------------------------------------------


def test_reference_import_first_then_a_strict_bind_refuses(tmp_path: Path) -> None:
    """Fails if the strict bind stopped refusing against the recorded claim
    (the unchanged half of the mutual exclusion)."""
    result = _run(
        """
        install_spies()
        import dotmac_kernel.db as db
        assert BUILT["create_engine"] == 2, BUILT
        assert sr._reference_claimed is True
        runtime = DatabaseRuntime(engine=create_engine("sqlite://"))
        try:
            bind_database_runtime(runtime, required=True)
        except RuntimeBindingError as exc:
            assert "already claimed" in str(exc)
        else:
            raise AssertionError("a strict bind succeeded after the reference form")
        assert sr._binding is None
        # An OPTIONAL bind is still allowed (unchanged), and the module is
        # still the reference form with real engines.
        assert db.engine is db.runtime.engine
        print("PASS reference first: a later strict bind refused")
        """,
        tmp_path,
        env_extra=_REFERENCE_ENV,
    )
    _ok(result, "PASS reference first: a later strict bind refused")


def test_an_optional_binding_does_not_turn_the_import_strict(tmp_path: Path) -> None:
    """Only `required=True` strictness switches the import to the strict form;
    an optional binding leaves today's behaviour (reference form, claim)."""
    result = _run(
        """
        runtime = DatabaseRuntime(engine=create_engine("sqlite://"))
        bind_database_runtime(runtime, required=False)
        import dotmac_kernel.db as db
        assert db.engine is db.runtime.engine
        assert sr._reference_claimed is True
        print("PASS optional binding: import stays the reference form")
        """,
        tmp_path,
        env_extra=_REFERENCE_ENV,
    )
    _ok(result, "PASS optional binding: import stays the reference form")


# ---------------------------------------------------------------------------
# The race: one lock, exactly one winner.
# ---------------------------------------------------------------------------


def test_the_import_and_the_strict_bind_decide_under_one_lock_with_one_winner(
    tmp_path: Path,
) -> None:
    """Three parts, all in one fresh interpreter.

    1. *Both orders, forced.* Bind then import (strict form, nothing built,
       slot unclaimed); import then bind (bind refused, engines built). Each is
       asserted to have been seen.
    2. *The lock, held by the test.* `_claim_lock` is held while a binder and an
       importer are started; after a pause NEITHER may have finished (each is
       blocked on the one lock). Released, exactly one of the two outcomes
       follows. With the lock removed from either side that side finishes while
       the test still holds it, and the assertion fails.
    3. *Forbidden outcomes never occur:* a successful strict bind with engines
       reachable, both refused, an import that raises."""
    result = _run(
        """
        import sys
        import threading
        import dotmac_kernel
        install_spies()

        def reset():
            sr._binding = None
            sr._reference_claimed = False
            sys.modules.pop("dotmac_kernel.db", None)
            if hasattr(dotmac_kernel, "db"):
                delattr(dotmac_kernel, "db")

        def do_bind(runtime, out):
            try:
                bind_database_runtime(runtime, required=True)
                out["bind"] = "ok"
            except RuntimeBindingError:
                out["bind"] = "refused"
            except BaseException as exc:
                out["bind"] = repr(exc)

        def do_import(out):
            try:
                import dotmac_kernel.db  # noqa: F401
                out["import"] = "ok"
            except BaseException as exc:
                out["import"] = repr(exc)

        def check(out, built):
            assert out["import"] == "ok", out
            db = sys.modules["dotmac_kernel.db"]
            if out["bind"] == "ok":
                assert sr._binding is not None and sr._binding.required
                assert sr._reference_claimed is False, out
                assert built == 0, (built, out)
                refuses(lambda: db.engine, "engine")
                refuses(lambda: db.runtime, "runtime")
                return "bind"
            assert out["bind"] == "refused", out
            assert sr._binding is None, out
            assert sr._reference_claimed is True, out
            assert built == 2, (built, out)
            assert db.engine is db.runtime.engine
            return "import"

        seen = {"bind": 0, "import": 0}

        # 1. both orders, forced.
        for first in ("bind", "import"):
            reset()
            runtime = DatabaseRuntime(engine=create_engine("sqlite://"))
            before = BUILT["create_engine"]
            out = {}
            if first == "bind":
                do_bind(runtime, out)
                do_import(out)
            else:
                do_import(out)
                do_bind(runtime, out)
            winner = check(out, BUILT["create_engine"] - before)
            assert winner == first, (winner, first)
            seen[winner] += 1
        assert seen == {"bind": 1, "import": 1}, seen

        # 2 + 3. contended rounds with the lock held by the test.
        for round_no in range(20):
            reset()
            runtime = DatabaseRuntime(engine=create_engine("sqlite://"))
            before = BUILT["create_engine"]
            out = {}
            threads = [
                threading.Thread(target=do_bind, args=(runtime, out)),
                threading.Thread(target=do_import, args=(out,)),
            ]
            sr._claim_lock.acquire()
            try:
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=0.15)
                    assert t.is_alive(), (
                        "a side finished while the claim lock was held: it "
                        "decides without the lock"
                    )
                assert out == {}, out
            finally:
                sr._claim_lock.release()
            for t in threads:
                t.join(timeout=30)
                assert not t.is_alive()
            seen[check(out, BUILT["create_engine"] - before)] += 1
        print("PASS race: one lock, exactly one winner every round", seen)
        """,
        tmp_path,
        env_extra=_REFERENCE_ENV,
    )
    _ok(result, "PASS race: one lock, exactly one winner every round")


# ---------------------------------------------------------------------------
# Unbound: unchanged.
# ---------------------------------------------------------------------------


def test_unbound_import_is_unchanged_eager_engines_atomic_claim_stable_names(
    tmp_path: Path,
) -> None:
    """Fails if the unbound path lost its eager build, its claim, a name, the
    stable identity FastAPI keys on, or its annotation resolution."""
    result = _run(
        """
        import pickle
        import typing
        install_spies()
        import dotmac_kernel.db as db
        from fastapi import Depends, FastAPI, Request
        assert BUILT["create_engine"] == 2 and BUILT["from_urls"] == 1, BUILT
        assert BUILT["pool"] >= 2, BUILT
        assert sr._reference_claimed is True
        assert "__getattr__" not in vars(db)
        for name in db.__all__:
            getattr(db, name)
        for name in PUBLIC:
            getattr(db, name)
        # Each name is one stable object for the life of the process.
        assert db.get_db is db.get_db and db.engine is db.runtime.engine
        assert db.SessionLocal is db.runtime.session_factory
        assert db.set_tenant == db.runtime.set_tenant
        assert db.get_db.__module__ == "dotmac_kernel.db"
        assert typing.get_type_hints(db.get_db)["request"] is Request
        assert pickle.loads(pickle.dumps(db.get_db)) is db.get_db
        # FastAPI keys dependency_overrides on dependency identity.
        app = FastAPI()
        @app.get("/x")
        def route(session=Depends(db.get_db)):
            return {"s": session}
        app.dependency_overrides[db.get_db] = lambda: "overridden"
        from fastapi.testclient import TestClient
        assert TestClient(app).get("/x").json() == {"s": "overridden"}
        # Monkeypatching these attributes still works.
        original = db.engine
        db.engine = "patched"
        assert db.engine == "patched"
        db.engine = original
        # Unknown names keep the stock AttributeError message.
        try:
            db.no_such_name
        except AttributeError as exc:
            assert "has no attribute" in str(exc)
        assert set(db.__all__) <= set(dir(db))
        try:
            other = DatabaseRuntime(engine=create_engine("sqlite://"))
            bind_database_runtime(other, required=True)
        except RuntimeBindingError:
            pass
        else:
            raise AssertionError("strict bind after the reference form must refuse")
        print("PASS unbound: unchanged")
        """,
        tmp_path,
        env_extra=_REFERENCE_ENV,
    )
    _ok(result, "PASS unbound: unchanged")


def test_unbound_import_still_costs_a_database_url(tmp_path: Path) -> None:
    """ADR-0066's eagerness is intact with no strict binding: the import still
    needs a parseable DSN, which is what keeps the two import guards honest."""
    result = _run(
        """
        try:
            import dotmac_kernel.db  # noqa: F401
        except Exception as exc:
            assert not isinstance(exc, RuntimeError) or "REQUIRED" not in str(exc)
            print("PASS unbound without a DSN: import fails", type(exc).__name__)
        else:
            raise AssertionError("dotmac_kernel.db imported without DATABASE_URL")
        """,
        tmp_path,
    )
    _ok(result, "PASS unbound without a DSN: import fails")


# ---------------------------------------------------------------------------
# Static shape of db.py: what the strict form may and may not contain.
# ---------------------------------------------------------------------------


def _db_tree() -> ast.Module:
    return ast.parse(DB_PY.read_text(encoding="utf-8"))


def _all_names(tree: ast.Module) -> list[str]:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            return [ast.literal_eval(elt) for elt in node.value.elts]  # type: ignore[attr-defined]
    raise AssertionError("db.py has no literal __all__")


def _branch_assigned_names(body: list[ast.stmt]) -> set[str]:
    names: set[str] = set()
    for node in body:
        if isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.FunctionDef | ast.ClassDef):
            names.add(node.name)
    return names


def _the_claim_if(tree: ast.Module) -> ast.If:
    ifs = [n for n in tree.body if isinstance(n, ast.If)]
    assert len(ifs) == 1, "db.py must have exactly one module-level branch"
    test = ifs[0].test
    assert (
        isinstance(test, ast.Call)
        and isinstance(test.func, ast.Name)
        and test.func.id == "_claim_reference_runtime_import"
    ), "the branch must be decided by the one atomic claim call"
    return ifs[0]


def test_refused_set_equals_what_the_reference_branch_really_defines() -> None:
    """A name added to the reference branch cannot be silently served (or
    silently AttributeError) in the strict form: the refused set is pinned to
    the names that branch assigns."""
    tree = _db_tree()
    branch = _the_claim_if(tree)
    defined = _branch_assigned_names(branch.body)
    expected = (set(_all_names(tree)) - {"conflict_savepoint"}) | {
        "SessionLocal",
        "PlatformSessionLocal",
    }
    assert defined == expected, sorted(defined ^ expected)
    # `conflict_savepoint` is bound OUTSIDE the branch, in both forms.
    top_imports = {
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert "conflict_savepoint" in top_imports


def _strict_branch_getattr(branch: ast.If) -> ast.FunctionDef | None:
    """The `__getattr__` in the else branch: directly, or under
    `if not TYPE_CHECKING:` (hidden from type checkers)."""
    for node in branch.orelse:
        if isinstance(node, ast.FunctionDef) and node.name == "__getattr__":
            return node
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.UnaryOp)
            and isinstance(node.test.op, ast.Not)
            and isinstance(node.test.operand, ast.Name)
            and node.test.operand.id == "TYPE_CHECKING"
        ):
            for inner in node.body:
                if isinstance(inner, ast.FunctionDef) and inner.name == "__getattr__":
                    return inner
    return None


def test_the_strict_branch_builds_nothing_and_module_scope_runs_only_the_claim() -> (
    None
):
    tree = _db_tree()
    branch = _the_claim_if(tree)
    forbidden = {"create_engine", "from_urls", "DatabaseRuntime", "settings"}
    for node in ast.walk(ast.Module(body=branch.orelse, type_ignores=[])):
        if isinstance(node, ast.Name):
            assert node.id not in forbidden, node.id
        if isinstance(node, ast.Import | ast.ImportFrom):
            raise AssertionError("the strict branch must import nothing")
    assert _strict_branch_getattr(branch) is not None
    # Outside the branch: imports, docstring, `__all__`, the name sets, and
    # nothing else that runs.
    allowed_assign = {
        "__all__",
        "_REFERENCE_ONLY_NAMES",
        "_REFERENCE_IMPORTED_NAMES",
    }
    for node in tree.body:
        if node is branch:
            continue
        if isinstance(node, ast.ImportFrom | ast.Import):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        assert isinstance(node, ast.Assign), ast.dump(node)
        assert {t.id for t in node.targets if isinstance(t, ast.Name)} <= allowed_assign


def test_the_reload_purge_set_equals_what_the_reference_branch_imports() -> None:
    """The strict form removes the names the reference branch imports, so the
    list is pinned to the imports actually in that branch."""
    tree = _db_tree()
    branch = _the_claim_if(tree)
    imported = {
        alias.asname or alias.name.split(".")[0]
        for node in branch.body
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    declared: set[str] | None = None
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "_REFERENCE_IMPORTED_NAMES"
                for t in node.targets
            )
            and isinstance(node.value, ast.Call)
        ):
            declared = set(ast.literal_eval(node.value.args[0]))
    assert declared == imported, (declared, imported)


def _kernel_public_exports():
    sys.path.insert(0, str(KERNEL_SOURCE))
    try:
        from dotmac_kernel import public_exports
    finally:
        sys.path.remove(str(KERNEL_SOURCE))
    return public_exports


def test_public_export_parser_reads_db_py_and_the_catalogue_is_byte_identical() -> None:
    """Runs the kernel's real export parser over the real `db.py` (the first
    draft's catalogue test compared two lists and never ran it)."""
    public_exports = _kernel_public_exports()
    assert public_exports._source_exports(DB_PY) == tuple(
        sorted(_all_names(_db_tree()))
    )
    derived = public_exports.derive_public_exports(KERNEL_SOURCE / "dotmac_kernel")
    assert derived == PUBLIC_EXPORTS.read_bytes()
    catalogue = json.loads(PUBLIC_EXPORTS.read_text(encoding="utf-8"))
    assert catalogue["modules"]["dotmac_kernel.db"]["exports"] == sorted(
        _all_names(_db_tree())
    )


_PARSER_HEADER = (
    "from typing import TYPE_CHECKING\n"
    "__all__ = ['kept', 'served']\n"
    "def kept(): ...\n"
)


def _exports_of(tmp_path: Path, body: str):
    module = tmp_path / "planted.py"
    module.write_text(_PARSER_HEADER + body, encoding="utf-8")
    return _kernel_public_exports()._source_exports(module)


def test_export_parser_credits_only_the_one_conditional_shape(tmp_path: Path) -> None:
    refused = _kernel_public_exports().PublicExportsFormatError
    accepted = (
        "if claim():\n    served = 1\nelse:\n"
        "    def __getattr__(name): raise AttributeError(name)\n"
    )
    assert _exports_of(tmp_path, accepted) == ("kept", "served")
    hidden = (
        "if claim():\n    served = 1\nelse:\n    if not TYPE_CHECKING:\n"
        "        def __getattr__(name): raise AttributeError(name)\n"
    )
    assert _exports_of(tmp_path, hidden) == ("kept", "served")
    only_else = (
        "if claim():\n    pass\nelse:\n    served = 1\n"
        "    def __getattr__(name): raise AttributeError(name)\n"
    )
    no_else = "if claim():\n    served = 1\n"
    no_getattr = "if claim():\n    served = 1\nelse:\n    other = 2\n"
    getattr_else = "else:\n    def __getattr__(name): raise AttributeError(name)\n"
    never_true = [
        f"if TYPE_CHECKING:\n    served = 1\n{getattr_else}",
        f"import typing\nif typing.TYPE_CHECKING:\n    served = 1\n{getattr_else}",
        f"if False:\n    served = 1\n{getattr_else}",
        f"import sys\nif sys.version_info < (3, 0):\n    served = 1\n{getattr_else}",
    ]
    for body in (only_else, no_else, no_getattr, *never_true):
        try:
            _exports_of(tmp_path, body)
        except refused:
            continue
        raise AssertionError(f"the parser accepted:\n{body}")


def test_session_runtime_claim_returns_a_decision_and_never_raises_for_strict() -> None:
    """The claim is the one place the decision is made: a boolean under the same
    lock `bind_database_runtime` takes, with the refusal text in one helper."""
    source = (KERNEL_SOURCE / "dotmac_kernel" / "session_runtime.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    claim = funcs["_claim_reference_runtime_import"]
    assert not any(isinstance(n, ast.Raise) for n in ast.walk(claim))
    assert "_claim_lock" in ast.unparse(claim)
    assert "_refuse_reference_runtime" in funcs
