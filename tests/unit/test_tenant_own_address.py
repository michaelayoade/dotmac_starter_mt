"""An installation of one company answers to the address its installer gave it,
and to no other name (D-2339). Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.middleware import tenant as tenant_module
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.models import Tenant, TenantDomain
from dotmac_kernel.tenancy import bind_single_tenant, clear_single_tenant_binding
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from tests.unit.test_tenant_middleware import _drive, _ok_inner_app

_ID = uuid4()
_NAME = "books.walk.test"


@pytest.fixture
def installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[SimpleNamespace]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Tenant.__table__.create(engine)
    TenantDomain.__table__.create(engine)
    with Session(engine) as db:
        db.add(Tenant(id=_ID, slug="made-up", name="Made-up"))
        db.commit()

    @contextmanager
    def session() -> Iterator[Session]:
        with Session(engine, expire_on_commit=False) as db:
            yield db

    settings = SimpleNamespace(
        tenancy="single",
        is_production=False,
        platform_root_domain="root.test",
        tenant_lookup_concurrency=8,
    )
    monkeypatch.setattr(tenant_module, "resolver_session", session)
    monkeypatch.setattr(tenant_module, "settings", settings)
    monkeypatch.chdir(tmp_path)  # no brand file but what a case writes
    monkeypatch.delenv("BRAND_CONFIG_PATH", raising=False)

    def address(value: str) -> None:
        monkeypatch.setenv("BRAND_APP_URL", value)
        reset_brand_cache()

    address("https://Books.Walk.Test.:8443/")
    bind_single_tenant("made-up", _ID)
    yield SimpleNamespace(settings=settings, address=address, engine=engine)
    clear_single_tenant_binding()
    reset_brand_cache()
    engine.dispose()


def _answered(host: str) -> int:
    app = TenantResolverMiddleware(_ok_inner_app)
    scope, status = _drive(app, "/api/v1/anything", host=host)
    company = scope["state"].get("tenant")
    assert (status == 200) == (company is not None and company.id == _ID)
    return status


@pytest.mark.parametrize(
    "host", [_NAME, "BOOKS.walk.test:9000", f"{_NAME}.", f"{_NAME}.:443"]
)
def test_the_installers_name_answers_for_the_company(
    installed: SimpleNamespace, host: str
) -> None:
    assert _answered(host) == 200


@pytest.mark.parametrize(
    "host", ["other.walk.test", "walk.test", f"x.{_NAME}", "localhost", ""]
)
def test_any_other_name_is_refused_as_before(
    installed: SimpleNamespace, host: str
) -> None:
    assert _answered(host) == 404


def test_a_name_under_the_root_domain_that_is_no_company_still_answers(
    installed: SimpleNamespace,
) -> None:
    installed.address("https://books.root.test")
    assert _answered("books.root.test") == 200
    assert _answered("other.root.test") == 404


def test_the_root_domain_stays_the_operators(installed: SimpleNamespace) -> None:
    installed.address("https://root.test")
    app = TenantResolverMiddleware(_ok_inner_app)
    scope, status = _drive(app, "/platform/anything", host="root.test")
    assert (status, scope["state"]["tenant"]) == (200, None)
    assert _answered("root.test.") == 404


def test_several_companies_are_as_before(installed: SimpleNamespace) -> None:
    installed.settings.tenancy = "multi"
    assert _answered(_NAME) == 404


def test_no_company_bound_answers_nobody(installed: SimpleNamespace) -> None:
    clear_single_tenant_binding()
    assert _answered(_NAME) == 404


def test_a_company_switched_off_is_not_answered(installed: SimpleNamespace) -> None:
    with Session(installed.engine) as db:
        db.get(Tenant, _ID).is_active = False  # type: ignore[union-attr]
        db.commit()
    assert _answered(_NAME) == 404


def test_no_address_answers_nobody(installed: SimpleNamespace) -> None:
    installed.address("")
    assert _answered(_NAME) == 404


@pytest.mark.parametrize("host", ["localhost", "app.localhost", "127.0.0.1"])
def test_a_local_address_answers_nobody_in_production(
    installed: SimpleNamespace, host: str
) -> None:
    installed.address(f"http://{host}:8000")
    assert _answered(host) == 200
    installed.settings.is_production = True
    assert _answered(host) == 404


@pytest.mark.parametrize("host", [".", ".."])
@pytest.mark.parametrize("address", ["", "http://localhost:8000"])
def test_a_host_of_dots_is_no_name(
    installed: SimpleNamespace, host: str, address: str
) -> None:
    installed.address(address)
    installed.settings.is_production = True
    assert _answered(host) == 404
