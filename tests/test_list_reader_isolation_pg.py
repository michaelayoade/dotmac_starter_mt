"""A real list reader on PostgreSQL as `app_user`, two tenants.

The reader gets its session and tenant from `ListContext`. Row-level security is
the second wall: even an id that is asked for by number comes back absent when it
belongs to the other tenant, through `records`, `ids`, `rows`, bulk and export.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel import list_bulk as bulk
from dotmac_kernel.list_export import export_list
from dotmac_kernel.lists import (
    ActionSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import (
    ColumnCatalogueSpec,
    ColumnSpec,
    EffectiveColumn,
    EffectiveColumns,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

KEY = b"k" * 32
ALICE = uuid.UUID(int=1)
PERMS = frozenset({"probe.read", "probe.close", "probe.export"})
CATALOGUE = ColumnCatalogueSpec(
    code="probe.list",
    columns=(ColumnSpec("name", LocalizedText("probe.name", "Name"), sortable=True),),
    default_sort="name",
)


def _t(i: str, d: str) -> LocalizedText:
    return LocalizedText(i, d)


class ProbeReader:
    """Plain SQL over the session in the context; no tenant filter of its own, so
    only the row-level rule stands between a tenant and the other's rows."""

    def page(self, ctx: ListContext, query: Any) -> Sequence[Mapping[str, Any]]:
        return self.rows(ctx, query, limit=25)

    def count(self, ctx: ListContext, query: Any) -> int:
        return int(ctx.db.execute(text("SELECT count(*) FROM list_probe")).scalar_one())

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        rows = ctx.db.execute(
            text(
                "SELECT id::text, name, state, 1 AS version "
                "FROM list_probe "
                "WHERE id::text = ANY(:ids)"
            ),
            {"ids": list(ids)},
        ).mappings()
        return {r["id"]: dict(r) for r in rows}

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [
            r[0]
            for r in ctx.db.execute(
                text("SELECT id::text FROM list_probe ORDER BY id LIMIT :n"),
                {"n": limit},
            )
        ]

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[Mapping[str, Any]]:
        return [
            dict(r)
            for r in ctx.db.execute(
                text(
                    "SELECT id::text, name, state, 1 AS version "
                    "FROM list_probe ORDER BY id LIMIT :n"
                ),
                {"n": limit},
            ).mappings()
        ]


def _close(
    ctx: ListContext,
    record_id: str,
    values: Mapping[str, str],
    expected_version: Any,
) -> None:
    ctx.db.execute(
        text("UPDATE list_probe SET state = 'closed' WHERE id::text = :i"),
        {"i": record_id},
    )


def _read_version(ctx: ListContext, record_id: str) -> str | None:
    found = ProbeReader().records(ctx, [record_id]).get(record_id)
    return None if found is None else str(found["version"])


SPEC = ListSpec(
    code="probe.list",
    title=_t("probe.title", "Probe"),
    route="probe",
    read="probe.read",
    columns="probe.list",
    reader=ProbeReader(),
    version=VersionSpec(of=lambda row: str(row["version"]), read=_read_version),
    actions=(
        ActionSpec(
            "close",
            _t("probe.close", "Close"),
            "probe.close",
            _close,
            confirm=_t("probe.close.c", "Closes"),
            bulk=True,
        ),
    ),
    export_permission="probe.export",
)


@pytest.fixture
def probe(admin_session: Session, tenant_a, tenant_b) -> Iterator[dict[str, list[str]]]:
    admin_session.execute(
        text(
            "CREATE TABLE list_probe (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
            "tenant_id uuid NOT NULL, name text NOT NULL, "
            "state text NOT NULL DEFAULT 'open')"
        )
    )
    admin_session.execute(text("ALTER TABLE list_probe ENABLE ROW LEVEL SECURITY"))
    admin_session.execute(text("ALTER TABLE list_probe FORCE ROW LEVEL SECURITY"))
    admin_session.execute(
        text(
            "CREATE POLICY probe_tenant ON list_probe USING "
            "(tenant_id = "
            "nullif(current_setting('app.current_tenant', true), '')::uuid)"
        )
    )
    admin_session.execute(text("GRANT SELECT, UPDATE ON list_probe TO app_user"))
    ids: dict[str, list[str]] = {"a": [], "b": []}
    for label, tenant in (("a", tenant_a), ("b", tenant_b)):
        for n in range(3):
            ids[label].append(
                admin_session.execute(
                    text(
                        "INSERT INTO list_probe (tenant_id, name) VALUES (:t, :n) "
                        "RETURNING id::text"
                    ),
                    {"t": str(tenant.id), "n": f"{label}{n}"},
                ).scalar_one()
            )
    admin_session.commit()
    try:
        yield ids
    finally:
        admin_session.rollback()
        admin_session.execute(text("DROP TABLE IF EXISTS list_probe"))
        admin_session.commit()


@pytest.fixture
def app_db(tenant_a) -> Iterator[Session]:
    engine = create_engine(os.environ["TEST_DATABASE_URL"], future=True)
    session = sessionmaker(bind=engine, autoflush=False)()
    session.execute(
        text("SELECT set_config('app.current_tenant', :t, false)"),
        {"t": str(tenant_a.id)},
    )
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def _ctx(db: Session, tenant) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant.id,
        # The export gate writes its own audit line and needs a named person.
        actor=SimpleNamespace(id=ALICE),
        actor_id=str(ALICE),
        now=datetime.now(UTC),
        permissions=PERMS,
        audience="staff",
    )


def test_the_other_tenants_ids_are_absent_everywhere(
    probe, app_db, tenant_a, tenant_b, admin_session
) -> None:
    ctx = _ctx(app_db, tenant_a)
    mine, theirs = probe["a"], probe["b"]
    # records: asked for by number, the other tenant's rows are not there
    got = SPEC.reader.records(ctx, [*mine, *theirs])
    assert set(got) == set(mine)
    # ids and rows: only this tenant's
    assert set(SPEC.reader.ids(ctx, {}, limit=100)) == set(mine)
    assert {r["name"] for r in SPEC.reader.rows(ctx, {}, limit=100)} == {
        "a0",
        "a1",
        "a2",
    }
    assert SPEC.reader.count(ctx, {}) == 3

    # bulk: a selection that names the other tenant's ids skips them and never
    # touches them
    preview = bulk.preview_bulk(ctx, SPEC, "close", [*mine[:1], *theirs], key=KEY)
    assert preview.ids == tuple(mine[:1])
    assert {sid for sid, why in preview.skipped} == set(theirs)
    assert {why for _, why in preview.skipped} == {bulk.SKIP_NOT_FOUND}
    result = bulk.run_bulk(ctx, SPEC, preview.token, key=KEY)
    assert [(o.id, o.outcome) for o in result.outcomes] == [(mine[0], bulk.DONE)]
    app_db.commit()
    states = dict(
        admin_session.execute(text("SELECT id::text, state FROM list_probe")).all()
    )
    assert states[mine[0]] == "closed"
    assert all(states[i] == "open" for i in theirs)

    # a token made for this tenant is refused for the other
    other = _ctx(app_db, tenant_b)
    with pytest.raises(bulk.BulkTokenInvalid):
        bulk.run_bulk(other, SPEC, preview.token, key=KEY)

    # select all matching goes through the same reader
    assert set(bulk.select_ids(ctx, SPEC, query={})) == set(mine)

    # export: the file holds this tenant's rows only
    columns = EffectiveColumns((EffectiveColumn("name", "Name", True),), "name", 25)
    out = export_list(
        ctx,
        SPEC,
        {},
        catalogue=CATALOGUE,
        columns=columns,
        filters={},
    )
    body = out.body.decode()
    assert out.row_count == 3
    assert "a0" in body and "b0" not in body
    line = app_db.execute(
        text("SELECT actor_id FROM audit_events WHERE action = 'list.export'")
    ).scalar_one()
    assert line == str(ALICE)
