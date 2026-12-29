"""`TENANCY=single` refuses to boot unless exactly one tenant exists.

This is the primary single-tenancy control. Refusing a wrong *host* only fires
if somebody tries; refusing to *start* with two tenant rows catches the hazard
itself — restored backup, migration rehearsal, a shared database someone meant
to split — at deploy time, whether or not anyone probes for it.

It also produces the binding the per-request gate uses, which is why the
identity is never configured: it is whatever the database actually held.
"""

from __future__ import annotations

from contextlib import contextmanager
from uuid import NAMESPACE_DNS, uuid5

import pytest
from dotmac_kernel import app_factory, session_runtime
from dotmac_kernel.tenancy import (
    SingleTenant,
    SingleTenantError,
    bound_single_tenant,
    clear_single_tenant_binding,
    resolve_single_tenant,
    single_tenant_binding,
)


class _FakeTenant:
    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.id = uuid5(NAMESPACE_DNS, slug)


class _FakeRuntime:
    """A stand-in `DatabaseRuntime`, resolved through `resolve_database_runtime`
    (kernel-runtime-composition-seam) rather than `dotmac_kernel.db` directly
    — `_tenancy_errors` no longer imports `dotmac_kernel.db` itself."""

    def __init__(self, resolver) -> None:
        self.resolver_session = resolver


def _fake_db(slugs: list[str]):
    class _Query:
        def order_by(self, *_a: object) -> _Query:
            return self

        def all(self) -> list[_FakeTenant]:
            return [_FakeTenant(s) for s in slugs]

    class _Session:
        def query(self, *_a: object) -> _Query:
            return _Query()

    @contextmanager
    def _resolver():
        yield _Session()

    return _resolver


@pytest.fixture(autouse=True)
def _unbound() -> None:
    clear_single_tenant_binding()
    yield
    clear_single_tenant_binding()


def _run(
    monkeypatch: pytest.MonkeyPatch, *, tenancy: str, slugs: list[str]
) -> list[str]:
    monkeypatch.setattr(app_factory.settings, "tenancy", tenancy, raising=False)
    monkeypatch.setattr(
        session_runtime,
        "resolve_database_runtime",
        lambda: _FakeRuntime(_fake_db(slugs)),
    )
    return app_factory._tenancy_errors()


def test_multi_tenant_does_not_check_or_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    """Many organisations cost nothing and bind nothing."""
    assert _run(monkeypatch, tenancy="multi", slugs=["a", "b", "c"]) == []
    assert single_tenant_binding() is None


def test_exactly_one_tenant_passes_and_binds(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(monkeypatch, tenancy="single", slugs=["academy"]) == []
    assert single_tenant_binding() == "academy"


def test_two_tenants_is_a_startup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The case the whole control exists for."""
    errors = _run(monkeypatch, tenancy="single", slugs=["academy", "someone-else"])
    assert len(errors) == 1
    assert "2 tenants" in errors[0]
    assert "someone-else" in errors[0], "the message must name what it found"
    assert single_tenant_binding() is None, "a failed check must not bind"


def test_no_tenants_is_a_startup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Declared single but empty: the deployment has nothing to serve."""
    errors = _run(monkeypatch, tenancy="single", slugs=[])
    assert len(errors) == 1
    assert "no tenant" in errors[0]
    assert single_tenant_binding() is None


def _unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def _boom():
        raise RuntimeError("connection refused at db.example.test")
        yield  # pragma: no cover

    monkeypatch.setattr(
        session_runtime, "resolve_database_runtime", lambda: _FakeRuntime(_boom)
    )


def test_an_unreachable_store_is_a_startup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deployment that cannot prove it holds one tenant does not start."""
    monkeypatch.setattr(app_factory.settings, "tenancy", "single", raising=False)
    _unreachable(monkeypatch)
    errors = app_factory._tenancy_errors()
    assert len(errors) == 1
    assert "could not be read (RuntimeError)" in errors[0]
    assert "db.example.test" not in errors[0]
    assert single_tenant_binding() is None


def test_resolve_returns_and_binds_id_and_slug(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        session_runtime,
        "resolve_database_runtime",
        lambda: _FakeRuntime(_fake_db(["Academy"])),
    )
    expected = uuid5(NAMESPACE_DNS, "Academy")
    assert resolve_single_tenant() == SingleTenant(expected, "Academy")
    assert bound_single_tenant() == SingleTenant(expected, "academy")


def test_a_failed_resolve_keeps_an_existing_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clearing it would open the host check to any tenant."""
    with _fake_db(["academy"])() as session:
        resolve_single_tenant(session)
    _unreachable(monkeypatch)
    with pytest.raises(SingleTenantError):
        resolve_single_tenant()
    assert single_tenant_binding() == "academy"
