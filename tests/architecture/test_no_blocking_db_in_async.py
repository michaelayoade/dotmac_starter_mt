"""No `async def` may do blocking database work on the event loop.

A blocking driver call inside an `async def` stops the whole process for as long
as the query waits. With a row lock held by another request that is a deadlock
of the event loop: the lock holder can never finish its response, so every
request, `/health` included, hangs until restart. FastAPI runs a plain `def`
route and dependency in a worker thread, so the rule is: handlers that touch the
database are `def` (read the body in a small async dependency), and middleware
that must look something up goes through `run_in_threadpool`/`asyncio.to_thread`.

What this test flags, inside any `async def` (route, dependency, middleware):
- a call whose receiver is a session or connection (`db.execute(...)`,
  `session.scalars(...)`, `conn.exec_driver_sql(...)`, ...);
- a call that passes a session or connection (`service.create(db, ...)`);
- a sync `with` that opens one (`with resolver_session() as db`, `engine.connect()`);
- a call to a function of the same module that does any of the above.
Passing a function to `run_in_threadpool`/`to_thread` is a reference, not a call,
and is therefore not flagged.

Exceptions are exact and named in `REASONED` below: the file, the function and
the reason. An entry that is no longer needed (the handler was fixed or removed)
FAILS the test, so the list can only shrink.

Scope: the application's own `app/` tree and every package source.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCAN = [ROOT / "app", *sorted((ROOT / "packages").glob("*/src"))]

#: {(relative path, function name): reason}. Exact entries only, and each one
#: must still be needed (`test_every_exception_is_still_needed`).
REASONED: dict[tuple[str, str], str] = {
    (
        "packages/dotmac-kernel/src/dotmac_kernel/request_sessions.py",
        "_exit",
    ): (
        "The commit itself goes to a worker thread through `run_sync`. The only "
        "other call is `abort_request_session(db)`, which sets a state flag on "
        "an in-memory object and runs no statement, so it cannot wait."
    ),
}

DB_METHODS = frozenset(
    {
        "execute", "scalar", "scalars", "query", "flush", "commit", "rollback",
        "refresh", "merge", "add", "add_all", "delete", "get", "begin",
        "begin_nested", "connection", "exec_driver_sql", "fetchall", "fetchone",
        "expire", "expunge", "close",
    }
)  # fmt: skip
_DB_NAME = re.compile(r"^(db|session|conn|connection|sess|admin_db|platform_db)$")
#: The two request-session dependencies, however they are imported.
_SESSION_DEPENDENCY = re.compile(r"get_(platform_)?db")
_SESSION_CALL = re.compile(
    r"(^|_)session(_factory)?$|^SessionLocal$|^resolver_session$|^connect$"
)


#: Handing a session to these runs the call in a worker thread: that is the fix.
_OFFLOADERS = frozenset({"run_in_threadpool", "to_thread", "run_sync"})


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_db_value(node: ast.AST, extra: frozenset[str] = frozenset()) -> bool:
    name = _name(node)
    return bool(
        name and (name in extra or _DB_NAME.match(name) or name.endswith("_session"))
    )


def _annotated_session(annotation: ast.AST | None) -> bool:
    """`Session`, `Session | None`, `"Session"`, `orm.Session`, `Optional[Session]`."""
    if annotation is None:
        return False
    return any(
        (isinstance(n, ast.Name) and n.id == "Session")
        or (isinstance(n, ast.Attribute) and n.attr == "Session")
        or (isinstance(n, ast.Constant) and n.value == "Session")
        for n in ast.walk(annotation)
    )


def _db_names(func: ast.AST) -> frozenset[str]:
    """Parameters of `func` that ARE a session whatever they are called: typed
    `Session`, or defaulted to `Depends(get_db)` / any `Depends(...get_db...)`."""
    args = func.args  # type: ignore[attr-defined]
    positional = [*args.posonlyargs, *args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    pairs = [
        *zip(positional, defaults, strict=True),
        *zip(args.kwonlyargs, args.kw_defaults, strict=True),
    ]
    found: set[str] = set()
    for arg, default in pairs:
        via_depends = (
            isinstance(default, ast.Call)
            and _name(default.func) == "Depends"
            and any(
                _SESSION_DEPENDENCY.search(ast.unparse(a)) is not None
                for a in default.args
            )
        )
        in_annotation = arg.annotation is not None and any(
            isinstance(n, ast.Call)
            and _name(n.func) == "Depends"
            and _SESSION_DEPENDENCY.search(ast.unparse(n))
            for n in ast.walk(arg.annotation)
        )
        if _annotated_session(arg.annotation) or via_depends or in_annotation:
            found.add(arg.arg)
    return frozenset(found)


def _is_self_call(node: ast.AST, names: set[str]) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "self"
        and node.func.attr in names
    )


def _own_nodes(func: ast.AST):
    """Nodes of `func` without descending into nested function definitions."""
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            stack.extend(ast.iter_child_nodes(node))


def _direct_db_lines(func: ast.AST) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    names = _db_names(func)
    for node in _own_nodes(func):
        if isinstance(node, ast.Call):
            f = node.func
            if (
                isinstance(f, ast.Attribute)
                and f.attr in DB_METHODS
                and _is_db_value(f.value, names)
            ):
                found.append((node.lineno, f"{ast.unparse(f)}(...)"))
            elif _name(f) not in _OFFLOADERS and any(
                _is_db_value(a, names)
                for a in [*node.args, *(k.value for k in node.keywords)]
            ):
                found.append((node.lineno, f"{ast.unparse(f)}(... session ...)"))
        elif isinstance(node, ast.With):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call) and _SESSION_CALL.search(
                    _name(ctx.func) or ""
                ):
                    found.append((node.lineno, f"with {ast.unparse(ctx)}"))
    return found


def _violations(*, ignore_reasoned: bool = False) -> list[str]:
    out: list[str] = []
    for base in SCAN:
        for path in sorted(base.rglob("*.py")):
            rel = str(path.relative_to(ROOT))
            if "/tests/" in rel or "/migrations/" in rel:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:  # pragma: no cover
                continue
            funcs = [
                n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
            ]  # fmt: skip
            touching = {
                f.name for f in tree.body
                if isinstance(f, ast.FunctionDef) and _direct_db_lines(f)
            }  # fmt: skip
            # Same-module closure over module-level sync functions called by
            # bare name. Methods are not followed: a method name such as `hit`
            # is shared by unrelated classes, so a name match would be a guess.
            sync_top = [f for f in tree.body if isinstance(f, ast.FunctionDef)]
            changed = True
            while changed:
                changed = False
                for f in sync_top:
                    if f.name in touching:
                        continue
                    if any(
                        isinstance(n, ast.Call)
                        and isinstance(n.func, ast.Name)
                        and n.func.id in touching
                        for n in _own_nodes(f)
                    ):
                        touching.add(f.name)
                        changed = True
            # Methods: follow `self.<name>(...)` inside the same class only, which
            # is unambiguous (unlike a bare attribute name on another object).
            self_hits: dict[int, set[str]] = {}
            for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
                methods = [m for m in cls.body if isinstance(m, ast.FunctionDef)]
                bad = {m.name for m in methods if _direct_db_lines(m)}
                grew = True
                while grew:
                    grew = False
                    for m in methods:
                        if m.name not in bad and any(
                            _is_self_call(n, bad) for n in _own_nodes(m)
                        ):
                            bad.add(m.name)
                            grew = True
                for m in cls.body:
                    if isinstance(m, ast.AsyncFunctionDef):
                        self_hits[id(m)] = bad
            for f in funcs:
                if not isinstance(f, ast.AsyncFunctionDef):
                    continue
                if not ignore_reasoned and (rel, f.name) in REASONED:
                    continue
                hits = (
                    _direct_db_lines(f)
                    + [
                        (n.lineno, f"{ast.unparse(n.func)}(...) does database work")
                        for n in _own_nodes(f)
                        if isinstance(n, ast.Call)
                        and isinstance(n.func, ast.Name)
                        and n.func.id in touching
                    ]
                    + [
                        (n.lineno, f"{ast.unparse(n.func)}(...) does database work")
                        for n in _own_nodes(f)
                        if _is_self_call(n, self_hits.get(id(f), set()))
                    ]
                )
                out.extend(f"{rel}:{line} async {f.name}: {why}" for line, why in hits)
    return out


def test_no_async_function_does_blocking_database_work():
    assert not _violations(), (
        "blocking database work inside `async def` stalls the event loop; make "
        "the handler a plain `def` (read the form in an async dependency) or run "
        "the lookup with run_in_threadpool:\n  " + "\n  ".join(_violations())
    )


def test_the_rule_has_no_unreasoned_exceptions():
    for key, reason in REASONED.items():
        assert len(reason.strip()) > 40, f"{key}: give the reason"


def _stale_exceptions(reasoned) -> list[tuple[str, str]]:
    flagged = {
        (line.split(":", 1)[0], line.split(" async ", 1)[1].split(":", 1)[0])
        for line in _violations(ignore_reasoned=True)
    }
    return sorted(set(reasoned) - flagged)


def test_every_exception_is_still_needed():
    """An entry whose handler no longer does blocking work must be removed."""
    stale = _stale_exceptions(REASONED)
    assert not stale, f"remove these exceptions, they are no longer needed: {stale}"


def test_a_stale_exception_is_detected():
    """Negative control: an entry for a handler that does no such work fails."""
    planted = {**REASONED, ("app/main.py", "health"): "made-up entry"}
    assert _stale_exceptions(planted) == [("app/main.py", "health")]


def test_the_scanner_sees_the_known_bad_shapes():
    bad = ast.parse(
        "async def a(db):\n    db.execute(1)\n"
        "async def b(db):\n    helper(db)\n"
        "async def c():\n    with resolver_session() as db:\n        pass\n"
        "def d(db):\n    db.scalars(1)\n"
        "async def e():\n    d(None)\n"
    )
    funcs = list(bad.body)
    assert _direct_db_lines(funcs[0]) and _direct_db_lines(funcs[1])
    assert _direct_db_lines(funcs[2]) and _direct_db_lines(funcs[3])
    assert not _direct_db_lines(funcs[4])  # e() is caught only via the closure


def test_a_session_under_another_name_is_still_seen():
    """Negative controls: the receiver is not called db/session/conn."""
    src = ast.parse(
        "async def typed(handle: Session):\n    handle.execute(1)\n"
        "async def dep(h=Depends(get_db)):\n    h.scalars(1)\n"
        "async def dep2(h: Annotated[X, Depends(get_db)]):\n    h.flush()\n"
        "async def passed(handle: 'Session'):\n    helper(handle)\n"
        "async def harmless(handle: Other):\n    handle.execute(1)\n"
    )
    typed, dep, _dep2, passed, harmless = src.body
    assert _direct_db_lines(typed)
    assert _direct_db_lines(dep)
    assert _direct_db_lines(passed)
    assert not _direct_db_lines(harmless)


def test_a_platform_session_dependency_is_seen_too():
    """Negative control for `get_platform_db` (the first draft missed it)."""
    src = ast.parse(
        "async def platform(h=Depends(kernel_db.get_platform_db)):\n    h.scalars(1)\n"
        "async def annotated(h: Annotated[X, Depends(get_platform_db)]):\n"
        "    h.flush()\n"
        "async def other(h=Depends(get_settings)):\n    h.scalars(1)\n"
    )
    platform, annotated, other = src.body
    assert _direct_db_lines(platform)
    assert _direct_db_lines(annotated)
    assert not _direct_db_lines(other)
