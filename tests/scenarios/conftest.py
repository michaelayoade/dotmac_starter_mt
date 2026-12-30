"""The scenarios run on the same composed app and database as the kit.

A walk has a company of its own: it opens its books, hires its people and asks
for "the only one" without meeting what an earlier walk of the file left. A
file whose walks share one company says so by taking ``shared_world``; in it
the books are opened once, by the file's own fixture.

The database is the file's, so the earlier walks' companies stay beside the
walk's. The suite states TENANCY=multi and the kit always makes a second
company, so no walk proves an installation that says TENANCY=single.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_kernel import app_keys, config
from dotmac_kernel.tenancy import clear_single_tenant_binding
from dotmac_kernel.testing.commands import Actor, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.template_database import TemplateDatabases
from sqlalchemy import create_engine, text

from app.example.assembly import assembly
from tests.test_every_kind import _RECORDS, database, made_world  # noqa: F401


@pytest.fixture(autouse=True)
def unbound() -> Iterator[None]:
    """A page that asks for "the only company" binds the whole process to it
    (the Modules page does): the next walk's pages would answer 404."""
    yield
    clear_single_tenant_binding()


@pytest.fixture(autouse=True)
def restore_mark(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Every installation has its restore mark beside it (D-2406): without one
    its published lists are closed. The walks' app keys live in the process, so
    the folder holds the mark alone."""
    (tmp_path / "restore-mark" / "web").mkdir(parents=True)
    (tmp_path / "restore-mark" / "web" / "restore.mark").write_text(
        "mark-of-the-walk\n"
    )
    monkeypatch.setenv(app_keys.DIR_ENV_VAR, str(tmp_path / "restore-mark"))


@pytest.fixture
def templates() -> Iterator[TemplateDatabases]:
    """The databases a walk of the reference transaction is made from."""
    # here, not above: it loads the staff application's walk
    from tests.scenarios.reference_run import templates_of_a_run

    with templates_of_a_run() as made:
        yield made


@pytest.fixture
def reaches_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test installation whose own mail reaches nobody: what a start keeps
    with OWN_MAIL_REACHES_NOBODY=yes. The lock itself is asked as live."""
    monkeypatch.setattr(config.settings, "own_mail_reaches_nobody", "yes")
    said = config.resolve_own_mail(
        assembly.own_mail_reaches_nobody,
        attached=False,
        production=config.in_production(),
    )
    monkeypatch.setattr(config, "_mail", [said])


def _own_company(urls: dict[str, str]) -> Iterator[World]:
    """``made_world`` of the kit with slugs of its own: the kit's two are the
    same every time, so it can be called only once in a database."""
    organisations = (uuid.uuid4(), uuid.uuid4())
    admin = create_engine(urls["super"])
    with admin.begin() as connection:
        for organisation in organisations:
            connection.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, is_active) "
                    "VALUES (:id, :slug, :slug, true)"
                ),
                # the slug is the host the walk's browser asks
                {"id": organisation, "slug": f"walk-{organisation.hex[:12]}"},
            )
    admin.dispose()
    engine = create_engine(urls["app"])
    person = str(uuid.uuid4())

    @contextmanager
    def context(organisation: UUID, rights: frozenset[str]):
        actor = Actor(engine, organisation, person, frozenset(rights))
        with tenant_session(engine, organisation) as db:
            actor.sign_in(db)
            yield actor.context(db)

    yield World(context, *organisations, _RECORDS)
    engine.dispose()


@pytest.fixture
def world(database: dict[str, str]) -> Iterator[World]:  # noqa: F811
    yield from _own_company(database)


@pytest.fixture(scope="module")
def shared_world(database: dict[str, str]) -> Iterator[World]:  # noqa: F811
    yield from made_world(database)
