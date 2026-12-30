"""Route dependencies defer DB construction without taking transaction ownership.

`deps.get_db`/`deps.get_platform_db` resolve the runtime through
`resolve_database_runtime()` (kernel-runtime-composition-seam), not by importing
`dotmac_kernel.db` directly. That is what lets a product install its own
`DatabaseRuntime` and have these two adapters serve it unchanged; a fake
runtime here proves the delegation without needing a real engine.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from dotmac_kernel import deps


class _FakeRuntime:
    """A minimal stand-in for `DatabaseRuntime`, carrying only the two
    generator methods these adapters call."""

    def __init__(self, *, request_session=None, platform_request_session=None):
        if request_session is not None:
            self.request_session = request_session
        if platform_request_session is not None:
            self.platform_request_session = platform_request_session


def test_tenant_dependency_delegates_when_the_request_resolves(monkeypatch) -> None:
    request = Mock()
    request.state.tenant = None
    session = object()
    events: list[object] = []

    def owned(tenant_id):
        events.append(tenant_id)
        yield session
        events.append("closed")

    monkeypatch.setattr(
        deps, "resolve_database_runtime", lambda: _FakeRuntime(request_session=owned)
    )

    dependency = deps.get_db(request)
    assert next(dependency) is session
    with pytest.raises(StopIteration):
        next(dependency)
    # No tenant on request.state -> None is passed through, same as the
    # reference runtime's own `get_db` did before the seam existed.
    assert events == [None, "closed"]


def test_tenant_dependency_passes_the_resolved_tenant_id(monkeypatch) -> None:
    request = Mock(scope={})  # no app, so no bound person source
    request.state.tenant = Mock(id="tenant-123")
    session = object()
    seen: list[object] = []

    def owned(tenant_id):
        seen.append(tenant_id)
        yield session

    monkeypatch.setattr(
        deps, "resolve_database_runtime", lambda: _FakeRuntime(request_session=owned)
    )

    dependency = deps.get_db(request)
    assert next(dependency) is session
    assert seen == ["tenant-123"]


def test_platform_dependency_delegates_when_the_request_resolves(monkeypatch) -> None:
    session = object()
    events: list[str] = []

    def owned():
        events.append("opened")
        yield session
        events.append("closed")

    monkeypatch.setattr(
        deps,
        "resolve_database_runtime",
        lambda: _FakeRuntime(platform_request_session=owned),
    )

    dependency = deps.get_platform_db()
    assert next(dependency) is session
    with pytest.raises(StopIteration):
        next(dependency)
    assert events == ["opened", "closed"]


def test_web_auth_uses_the_same_dependency_override_identity() -> None:
    import dotmac_kernel.web_deps as web_deps

    assert web_deps.get_db is deps.get_db


# ── scope cases: one session per request, kept in the request scope ─────────


def _yielding(session=None):
    def owned(*_args):
        yield session if session is not None else object()

    return owned


def _routed_scope() -> dict:
    """A scope as FastAPI leaves it while it solves dependencies of a matched
    route: the inner stack on 0.121 and later, the matched route below 0.118."""
    from contextlib import AsyncExitStack

    from dotmac_kernel.request_sessions import FUNCTION_STACK_KEY, fastapi_minor

    if fastapi_minor() >= (0, 121):
        return {"type": "http", FUNCTION_STACK_KEY: AsyncExitStack()}
    from fastapi.routing import APIRoute

    return {"type": "http", "route": APIRoute("/x", lambda: None)}


def _http_request(tenant_id=None, scope_extra=None, routed=True):
    scope = {**(_routed_scope() if routed else {"type": "http"}), **(scope_extra or {})}
    request = Mock()
    request.scope = scope
    request.state.tenant = None if tenant_id is None else Mock(id=tenant_id)
    return request


def test_the_same_request_gets_the_same_session_from_both_adapters(monkeypatch) -> None:
    opened: list[object] = []

    def owned(tenant_id):
        session = object()
        opened.append(session)
        yield session

    runtime = _FakeRuntime(request_session=owned)
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    request = _http_request("t1")
    first = deps.get_db(request)
    second = deps.get_db(request)
    session = next(first)
    assert next(second) is session
    assert opened == [session]
    with pytest.raises(StopIteration):
        next(second)
    # the owner, not the sharer, closes: the store entry is gone afterwards
    with pytest.raises(StopIteration):
        next(first)
    assert next(deps.get_db(request)) is not session


def test_a_different_tenant_id_in_the_same_request_gets_its_own_session(
    monkeypatch,
) -> None:
    runtime = _FakeRuntime(request_session=_yielding())
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    request = _http_request("t1")
    one = next(deps.get_db(request))
    request.state.tenant = Mock(id="t2")
    two = next(deps.get_db(request))
    assert one is not two


def test_a_mock_or_websocket_connection_is_delegated_untouched(monkeypatch) -> None:
    session = object()
    runtime = _FakeRuntime(platform_request_session=_yielding(session))
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    websocket = Mock()
    websocket.scope = {"type": "websocket"}
    assert next(deps.get_platform_db(websocket)) is session
    assert next(deps.get_platform_db(Mock())) is session  # scope is not a dict


def test_a_routed_request_without_the_inner_stack_refuses_on_new_fastapi(
    monkeypatch,
) -> None:
    import fastapi
    from dotmac_kernel import request_sessions

    runtime = _FakeRuntime(platform_request_session=_yielding())
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    request = Mock()
    from fastapi.routing import APIRoute

    request.scope = {"type": "http", "route": APIRoute("/x", lambda: None)}
    monkeypatch.setattr(fastapi, "__version__", "0.119.0")
    with pytest.raises(RuntimeError, match="before the response"):
        next(deps.get_platform_db(request))
    monkeypatch.setattr(fastapi, "__version__", "0.117.1")  # closes early itself
    assert next(deps.get_platform_db(request)) is not None
    assert request_sessions.FUNCTION_STACK_KEY == "fastapi_function_astack"


def test_a_session_outside_a_routed_call_is_separate_and_not_shared(
    monkeypatch,
) -> None:
    opened: list[object] = []

    def owned(tenant_id):
        session = object()
        opened.append(session)
        yield session

    runtime = _FakeRuntime(request_session=owned)
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    middleware = _http_request("t1", routed=False)  # opened by hand, before routing
    by_hand = deps.get_db(middleware)
    session = next(by_hand)
    routed = _http_request("t1")
    routed.scope["dotmac_kernel.request_sessions"] = middleware.scope.get(
        "dotmac_kernel.request_sessions", {}
    )
    assert next(deps.get_db(routed)) is not session
    assert "dotmac_kernel.request_sessions" not in middleware.scope  # never stored
    by_hand.close()


def test_a_stored_session_is_shared_only_within_the_call_that_stored_it(
    monkeypatch,
) -> None:
    opened: list[object] = []

    def owned(tenant_id):
        session = object()
        opened.append(session)
        yield session

    runtime = _FakeRuntime(request_session=owned)
    monkeypatch.setattr(deps, "resolve_database_runtime", lambda: runtime)
    request = _http_request("t1")
    one = deps.get_db(request)
    first = next(one)
    two = deps.get_db(request)
    assert next(two) is first  # same call: shared
    # a different routed call writes its own marker into the same scope dict
    key = "route" if "route" in request.scope else "fastapi_function_astack"
    from contextlib import AsyncExitStack

    from fastapi.routing import APIRoute

    request.scope[key] = (
        APIRoute("/y", lambda: None) if key == "route" else AsyncExitStack()
    )
    three = deps.get_db(request)
    assert next(three) is not first
    for gen in (three, two, one):
        gen.close()
