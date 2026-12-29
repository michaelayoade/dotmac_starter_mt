# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""Which record is which in the other app, as ``app_user`` on PostgreSQL."""

from __future__ import annotations

import contextlib
import os
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from dotmac_integration import mapping
from dotmac_integration.manifest import module
from dotmac_kernel import permissions as kernel_permissions
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_kernel.signed_in import SignedInPerson
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.test_integration_isolation import (
    INTEGRATION_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    migrated_scratch,  # noqa: F401
)
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    _connection,
    _count,
    app,
    organisations,
)


@pytest.fixture(autouse=True)
def _rights():
    previous = kernel_permissions.active_permissions()
    install_permissions(PermissionCatalogue.from_manifests([module]))
    yield
    install_permissions(previous)


def _person(tenant_id: uuid.UUID, *codes: str) -> SignedInPerson:
    return SignedInPerson(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        display_name="Someone",
        email=None,
        audience=None,
        permissions=frozenset(codes),
    )


def _new(app, tenant_id: uuid.UUID) -> uuid.UUID:
    with app(tenant_id) as db:
        installation = _connection(db, tenant_id)
        db.commit()
    return installation


def _links(db, at) -> int:
    """The rows of this test's own connection; the database is shared."""
    return db.execute(
        text(
            "SELECT count(*) FROM mod_intg.tenant_record_links"
            " WHERE installation_id = :i"
        ),
        {"i": at["installation_id"]},
    ).scalar_one()


def _at(tenant_id: uuid.UUID, installation: uuid.UUID, kind: str = "person"):
    return {"tenant_id": tenant_id, "installation_id": installation, "kind": kind}


def test_one_live_partner_on_each_side_and_history_stays(app, organisations):
    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    with app(mine) as db:
        first, new = mapping.link(db, **at, own_id="a", other_id="x")
        again, repeated = mapping.link(db, **at, own_id="a", other_id="x")
        assert (new, repeated, again.id) == (True, False, first.id)
        for own_id, other_id in (("a", "y"), ("b", "x")):
            with pytest.raises(mapping.MappingConflict):
                mapping.link(db, **at, own_id=own_id, other_id=other_id)
        # Another kind of record has ids of its own.
        mapping.link(db, **at | {"kind": "project"}, own_id="a", other_id="x")
        assert mapping.partners(db, **at, side="own", ids=["a", "b"]) == {"a": "x"}
        assert mapping.partners(db, **at, side="other", ids=["x"]) == {"x": "a"}
        unmapped = mapping.unmapped(db, **at, side="own", ids=["c", "a", "b", "c"])
        assert unmapped == ("c", "b")
        db.commit()


def test_a_removed_record_ends_its_link_and_takes_no_new_one(app, organisations):
    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    with app(mine) as db:
        mapping.link(db, **at, own_id="a", other_id="x")
        mapping.link(db, **at, own_id="b", other_id="y")
        assert mapping.record_removed(db, **at, side="own", record_id="a")
        assert not mapping.record_removed(db, **at, side="own", record_id="a")
        assert mapping.record_removed(db, **at, side="other", record_id="y")
        for own_id, other_id in (("a", "x"), ("a", "z"), ("c", "y")):
            with pytest.raises(mapping.MappingConflict, match="removed"):
                mapping.link(db, **at, own_id=own_id, other_id=other_id)
        # The one that stayed is free for another partner.
        mapping.link(db, **at, own_id="c", other_id="x")
        mapping.link(db, **at, own_id="b", other_id="w")
        assert _links(db, at) == 4
        db.commit()


def test_record_and_link_save_together_or_not_at_all(app, organisations):
    mine, _ = organisations
    installation = _new(app, mine)
    at = _at(mine, installation)
    with app(mine) as db:
        connections = _count(db, "tenant_connector_installations")
    with app(mine) as db:
        _connection(db, mine)  # standing for the record the app saves
        mapping.link(db, **at, own_id="a", other_id="x")
        db.rollback()
    with app(mine) as db:
        assert _links(db, at) == 0
        assert _count(db, "tenant_connector_installations") == connections


def test_the_other_organisation_sees_and_touches_nothing(app, organisations):
    mine, theirs = organisations
    installation = _new(app, mine)
    with app(mine) as db:
        mapping.link(db, **_at(mine, installation), own_id="a", other_id="x")
        db.commit()
    with app(theirs) as db:
        at = _at(theirs, installation)
        assert _links(db, at) == 0
        assert mapping.partners(db, **at, side="own", ids=["a"]) == {}
        with pytest.raises(mapping.MappingError, match="no such connection"):
            mapping.record_removed(db, **at, side="own", record_id="a")
        with pytest.raises(DBAPIError):
            mapping.link(db, **at, own_id="b", other_id="y")


@pytest.mark.parametrize(
    "pairs",
    [(("a", "x"), ("a", "y")), (("a", "x"), ("b", "x")), (("a", "x"), ("a", "x"))],
)
def test_two_links_at_the_same_time(app, organisations, pairs):
    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    started = threading.Barrier(2)
    results: list[object] = []

    def one(own_id: str, other_id: str) -> None:
        with app(mine) as db:
            started.wait(10)
            try:
                _, new = mapping.link(db, **at, own_id=own_id, other_id=other_id)
                db.commit()
                results.append(new)
            except Exception as exc:  # the assertion below names what it must be
                results.append(type(exc))

    threads = [threading.Thread(target=one, args=pair) for pair in pairs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    lost = False if pairs[0] == pairs[1] else mapping.MappingConflict
    assert sorted(results, key=str) == sorted([True, lost], key=str)
    with app(mine) as db:
        assert _links(db, at) == 1


def test_correcting_needs_the_right_and_a_reason_and_is_recorded(app, organisations):
    mine, theirs = organisations
    installation = _new(app, mine)
    at = _at(mine, installation)
    allowed = _person(mine, mapping.CORRECT_PERMISSION)
    fix = {"installation_id": installation, "kind": "person", "own_id": "a"}
    tenant = SimpleNamespace(id=mine)
    with app(mine) as db:
        mapping.link(db, **at, own_id="a", other_id="x")
        mapping.link(db, **at, own_id="b", other_id="y")
        for party in (_person(mine), _person(theirs, mapping.CORRECT_PERMISSION)):
            with pytest.raises(mapping.MappingNotPermitted):
                mapping.correct(
                    db, tenant=tenant, party=party, **fix, other_id="y", reason="r"
                )
        for bad in ({"other_id": "y", "reason": " "}, {"other_id": "", "reason": "r"}):
            with pytest.raises(mapping.MappingError):
                mapping.correct(db, tenant=tenant, party=allowed, **fix, **bad)
        assert _links(db, at) == 2
        mapping.correct(
            db, tenant=tenant, party=allowed, **fix, other_id="y", reason="mixed up"
        )
        assert mapping.partners(db, **at, side="own", ids=["a", "b"]) == {"a": "y"}
        ended = db.execute(
            text(
                "SELECT count(*) FROM mod_intg.tenant_record_links"
                " WHERE ended_as = 'corrected' AND end_reason = 'mixed up'"
                " AND ended_by = :who"
            ),
            {"who": str(allowed.id)},
        ).scalar_one()
        assert ended == 2
        audited = db.execute(
            text(
                "SELECT count(*) FROM audit_events"
                " WHERE action = 'integration.record_link.corrected'"
                " AND details->>'connection' = :i"
            ),
            {"i": str(installation)},
        ).scalar_one()
        assert audited == 1
        # A record brought back: only this way does a removed id link again.
        mapping.record_removed(db, **at, side="own", record_id="a")
        mapping.correct(
            db, tenant=tenant, party=allowed, **fix, other_id="y", reason="restored"
        )
        assert mapping.partners(db, **at, side="own", ids=["a"]) == {"a": "y"}
        db.commit()


def test_taking_in_existing_links_previews_and_is_all_or_nothing(app, organisations):
    mine, _ = organisations
    installation = _new(app, mine)
    at = _at(mine, installation)
    allowed = _person(mine, mapping.CORRECT_PERMISSION)
    tenant = SimpleNamespace(id=mine)
    pairs = [
        ("kept", "k"),
        ("new", "n"),
        ("taken", "other"),
        ("free", "k"),
        ("twice", "1"),
        ("twice", "2"),
        ("gone", "g"),
        ("blank", ""),
    ]
    with app(mine) as db:
        mapping.link(db, **at, own_id="kept", other_id="k")
        mapping.link(db, **at, own_id="taken", other_id="t")
        mapping.link(db, **at, own_id="gone", other_id="g")
        mapping.record_removed(db, **at, side="own", record_id="gone")
        found = mapping.preview_import(db, **at, pairs=pairs)
        assert found.new == (("new", "n"),)
        assert found.unchanged == (("kept", "k"),)
        assert [c.own_id for c in found.conflicts] == [
            "taken", "free", "twice", "twice", "gone", "blank",
        ]  # fmt: skip
        take = {"installation_id": installation, "kind": "person"}
        with pytest.raises(mapping.MappingConflict):
            mapping.import_links(db, tenant=tenant, party=allowed, **take, pairs=pairs)
        with pytest.raises(mapping.MappingNotPermitted):
            mapping.import_links(
                db, tenant=tenant, party=_person(mine), **take, pairs=[("new", "n")]
            )
        assert _links(db, at) == 3
        mapping.import_links(db, tenant=tenant, party=allowed, **take, pairs=pairs[:2])
        assert _links(db, at) == 4
        db.commit()


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM mod_intg.tenant_record_links",
        "UPDATE mod_intg.tenant_record_links SET other_id = 'z'",
        "UPDATE mod_intg.tenant_record_links SET own_id = 'z'",
        "UPDATE mod_intg.tenant_record_links SET ended_at = NULL, ended_as = NULL,"
        " end_reason = NULL, ended_by = NULL",
        "DELETE FROM mod_intg.tenant_connector_installations",
    ],
)
def test_app_user_only_adds_and_ends_links(app, organisations, statement):
    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    with app(mine) as db:
        mapping.link(db, **at, own_id="a", other_id="x")
        mapping.record_removed(db, **at, side="own", record_id="a")
        db.commit()
    with app(mine) as db, pytest.raises(DBAPIError):
        db.execute(text(statement))


def test_going_back_refuses_while_links_exist(
    app, organisations, migrated_scratch: tuple[str, str]
) -> None:
    from alembic.config import Config

    from alembic import command

    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    with app(mine) as db:
        mapping.link(db, **at, own_id="a", other_id="x")
        db.commit()
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations", f"{KERNEL_VERSIONS} {INTEGRATION_VERSIONS}"
    )
    os.environ["MIGRATION_DATABASE_URL"] = migrated_scratch[0]
    with pytest.raises(DBAPIError, match="ig_0023 downgrade refuses"):
        command.downgrade(cfg, "ig_0024_organisation_engine")
    with app(mine) as db:
        assert _links(db, at) == 1


def _refused(db, at, own_id: str, other_id: str) -> None:
    with pytest.raises(mapping.MappingConflict, match="removed"):
        mapping.link(db, **at, own_id=own_id, other_id=other_id)


def test_a_removal_is_remembered_without_a_link(app, organisations):
    mine, _ = organisations
    installation = _new(app, mine)
    at = _at(mine, installation)
    with app(mine) as db:
        # The removal arrives before the link.
        assert not mapping.record_removed(db, **at, side="own", record_id="late")
        _refused(db, at, "late", "L")
        # Both sides removed, one after the other.
        mapping.link(db, **at, own_id="a", other_id="x")
        mapping.record_removed(db, **at, side="own", record_id="a")
        mapping.record_removed(db, **at, side="other", record_id="x")
        _refused(db, at, "new", "x")
        # Unlinked by a person, then removed.
        mapping.link(db, **at, own_id="b", other_id="y")
        mapping.correct(
            db,
            tenant=SimpleNamespace(id=mine),
            party=_person(mine, mapping.CORRECT_PERMISSION),
            installation_id=installation,
            kind="person",
            own_id="b",
            other_id=None,
            reason="wrong pair",
        )
        mapping.record_removed(db, **at, side="own", record_id="b")
        _refused(db, at, "b", "y")
        rows = _links(db, at)
        mapping.record_removed(db, **at, side="own", record_id="b")
        assert _links(db, at) == rows
        assert mapping.partners(db, **at, side="own", ids=["late", "a", "b"]) == {}
        db.commit()


@pytest.mark.parametrize("first", ["removal", "link"])
def test_a_removal_and_a_link_at_the_same_time(app, organisations, first):
    mine, _ = organisations
    at = _at(mine, _new(app, mine))

    def removal(db) -> None:
        mapping.record_removed(db, **at, side="own", record_id="a")

    def make(db) -> None:
        with contextlib.suppress(mapping.MappingConflict):
            mapping.link(db, **at, own_id="a", other_id="x")

    act, then = (removal, make) if first == "removal" else (make, removal)

    def other() -> None:
        with app(mine) as db:
            then(db)
            db.commit()

    with app(mine) as db:
        act(db)
        thread = threading.Thread(target=other)
        thread.start()
        time.sleep(1)
        db.commit()
    thread.join(20)
    with app(mine) as db:
        assert mapping.partners(db, **at, side="own", ids=["a"]) == {}


@pytest.mark.parametrize(
    "columns, values",
    [
        ("own_id, other_id, ended_as", "'m', 'n', 'corrected'"),
        ("own_id, other_id, ended_as", "'m', 'n', 'removed_own'"),
        ("own_id, ended_as", "'m', 'removed_other'"),
    ],
)
def test_an_ended_row_is_added_only_as_a_removal(app, organisations, columns, values):
    mine, _ = organisations
    installation = _new(app, mine)
    with app(mine) as db, pytest.raises(DBAPIError):
        db.execute(
            text(
                "INSERT INTO mod_intg.tenant_record_links (id, tenant_id,"
                f" installation_id, kind, {columns}, ended_at, end_reason)"
                f" VALUES (gen_random_uuid(), :t, :i, 'k', {values}, now(), 'made up')"
            ),
            {"t": mine, "i": installation},
        )


def test_an_id_that_is_not_text_is_a_named_conflict(app, organisations):
    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    pairs = [(None, "z"), ("a", None), (7, "w"), ("", "e"), ("b", ["v"])]
    with app(mine) as db:
        found = mapping.preview_import(db, **at, pairs=pairs)
    assert (found.new, found.unchanged) == ((), ())
    assert [(c.own_id, c.other_id) for c in found.conflicts] == pairs
    assert all("id" in c.why for c in found.conflicts)


def test_the_check_for_removed_records_uses_its_indexes(app, organisations):
    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    for side in ("own", "other"):
        with app(mine) as db:
            db.execute(text("SET LOCAL enable_seqscan = off"))
            plan = db.execute(
                text(
                    "EXPLAIN SELECT 1 FROM mod_intg.tenant_record_links"
                    " WHERE tenant_id = :t AND installation_id = :i AND kind = 'k'"
                    f" AND {side}_id = 'a' AND ended_as = 'removed_{side}'"
                ),
                {"t": mine, "i": at["installation_id"]},
            ).scalars()
            assert f"ix_tenant_record_links_removed_{side}" in "\n".join(plan)


def test_very_many_links_in_one_save(app, organisations):
    """A first import is thousands of links in one transaction."""
    mine, _ = organisations
    at = _at(mine, _new(app, mine))
    with app(mine) as db:
        db.execute(
            text(
                "INSERT INTO mod_intg.tenant_record_links"
                " (id, tenant_id, installation_id, kind, own_id, other_id)"
                " SELECT gen_random_uuid(), :t, :i, 'k', 'o' || n, 'x' || n"
                " FROM generate_series(1, 20000) n"
            ),
            {"t": mine, "i": at["installation_id"]},
        )
        db.rollback()
