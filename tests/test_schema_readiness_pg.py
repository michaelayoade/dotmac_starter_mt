"""Readiness against a real database migrated by this assembly's env.py: behind,
equal, ahead and one module missing, read with the runtime login's own rights."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from dotmac_kernel import session_runtime
from dotmac_kernel.migrations.gate import version_locations_from_ini
from dotmac_kernel.monitoring.schema import SchemaCheck
from dotmac_kernel.session_runtime import DatabaseRuntime
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.assembly import assembly
from tests.test_app_health_pg import _url_as


def _check(config: Path | None = None) -> SchemaCheck:
    return SchemaCheck(
        config or assembly.migration_config,
        assembly.prerequisite_bindings,
        assembly.module_planes,
    )


def _rows(db: Session) -> set[str]:
    return set(db.scalars(text("SELECT version_num FROM public.alembic_version")))


@pytest.fixture
def admin() -> Generator[Session, None, None]:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if not url:
        pytest.skip("TEST_MIGRATION_DATABASE_URL not set — these tests need Postgres")
    engine = create_engine(url)
    with Session(engine) as db:
        yield db
        db.rollback()
    engine.dispose()


def _state_after(db: Session, remove: str = "", add: str = ""):
    """What the platform login sees once the rows are changed; rolled back."""
    if remove:
        db.execute(
            text("DELETE FROM public.alembic_version WHERE version_num LIKE :p"),
            {"p": remove},
        )
    if add:
        db.execute(text("INSERT INTO public.alembic_version VALUES (:v)"), {"v": add})
    db.execute(text("SET LOCAL ROLE platform_api"))
    state = _check().state(db)
    db.rollback()
    return state


def test_equal(admin) -> None:
    state = _state_after(admin)

    assert (state.behind, state.ahead) == ((), ())


def test_behind(admin) -> None:
    check = _check()
    check.state(admin)
    head = next(h for h in check._lines.heads if h.startswith("tk_"))
    older = check._lines._below[head][0]

    state = _state_after(admin, remove=head, add=older)

    assert state.behind == (("ticketing", head),)


def test_ahead(admin) -> None:
    head = next(r for r in _rows(admin) if r.startswith("tk_"))

    state = _state_after(admin, remove=head, add="tk_9999_newer")

    assert (state.behind, state.ahead) == ((), ("ticketing",))


def test_one_module_missing(admin) -> None:
    state = _state_after(admin, remove="ts\\_%")

    assert [module for module, _ in state.behind] == ["template_studio"]


@pytest.mark.parametrize("login", ["app_user", "platform_api"])
def test_the_runtime_logins_may_only_read_the_revisions(admin, login) -> None:
    may = {
        right: admin.scalar(
            text("SELECT has_table_privilege(:r, 'public.alembic_version', :p)"),
            {"r": login, "p": right},
        )
        for right in ("SELECT", "INSERT", "UPDATE", "DELETE")
    }

    assert may == {"SELECT": True, "INSERT": False, "UPDATE": False, "DELETE": False}


@pytest.fixture
def runtime(monkeypatch) -> Generator[DatabaseRuntime, None, None]:
    built = DatabaseRuntime.from_urls(
        database_url=_url_as("app_user"),
        platform_database_url=_url_as("platform_api"),
    )
    monkeypatch.setattr(session_runtime, "resolve_database_runtime", lambda: built)
    yield built
    built.engine.dispose()
    built.platform_engine.dispose()


def _newer_code(tmp_path: Path) -> Path:
    """The app's config, plus one ticketing revision the database has not run."""
    config = assembly.migration_config
    lines = _check()
    with Session(create_engine(os.environ["TEST_MIGRATION_DATABASE_URL"])) as db:
        lines.state(db)
    head = next(h for h in lines._lines.heads if h.startswith("tk_"))
    extra = tmp_path / "versions"
    extra.mkdir()
    (extra / "tk_9999_probe.py").write_text(
        f'revision = "tk_9999_probe"\ndown_revision = "{head}"\n'
        "def upgrade():\n    pass\n"
    )
    locations = [*version_locations_from_ini(config), extra]
    made = tmp_path / "alembic.ini"
    made.write_text(
        "[alembic]\nversion_locations = "
        + " ".join(str(path) for path in locations)
        + "\n"
    )
    return made


def test_ready_answers_503_and_names_the_module_until_migrated(
    runtime, monkeypatch, tmp_path
) -> None:
    from app.main import app

    check = app.state.schema_check
    client = TestClient(app)
    monkeypatch.setattr(check, "last", None)
    monkeypatch.setattr(check, "_lines", None)
    assert client.get("/health/ready").status_code == 200

    newer = _check(_newer_code(tmp_path))
    monkeypatch.setattr(check, "_composed", newer._composed)
    monkeypatch.setattr(check, "_lines", None)
    # A yes is kept: the database is not asked again.
    assert client.get("/health/ready").status_code == 200
    monkeypatch.setattr(check, "last", None)
    monkeypatch.setattr("dotmac_kernel.monitoring.health._states", {}, raising=False)
    import time

    time.sleep(app.state.monitoring_settings.health_reuse_seconds + 0.1)
    answer = client.get("/health/ready")

    assert answer.status_code == 503
    assert answer.json() == {
        "status": "database is behind",
        "modules": ["ticketing"],
    }
