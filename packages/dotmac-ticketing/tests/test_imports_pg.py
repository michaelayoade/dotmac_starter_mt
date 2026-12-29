# ruff: noqa: F811
"""Imports keep ids and dates, say nothing, and refuse by name."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import imports, reports
from dotmac_ticketing.contracts import (
    NO_GUARD,
    ImportChange,
    ImportComment,
    ImportConfirmation,
    ImportRelation,
    ImportTicket,
    LinkKind,
    LinkRef,
    PersonRole,
)
from dotmac_ticketing.lifecycle import Priority, Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketChange,
    TenantTicketComment,
    TicketCategory,
)
from dotmac_ticketing.ports import TicketingPorts, install_ticketing_ports
from sqlalchemy import func, select, text
from test_conversation_pg import (  # noqa: F401  (fixtures)
    People,
    Recorder,
    _reasons,
    admin,
    app,
    database,
    kit,
    tenant,
)
from ticketing_support import tenant_session

WHEN = datetime(2024, 5, 4, 10, 30, tzinfo=UTC)
LATER = datetime(2024, 5, 9, 16, 0, tzinfo=UTC)
STRANGER = uuid.uuid4()


def _record(**kw):
    base = {
        "id": uuid.uuid4(),
        "number": f"OLD-{uuid.uuid4().hex[:6]}",
        "title": "Router dead",
        "status": Status.RESOLVED,
        "priority": Priority.HIGH,
        "created_at": WHEN,
        "updated_at": LATER,
        "resolved_at": LATER,
    }
    return ImportTicket(**{**base, **kw})


@pytest.fixture
def wired(kit):
    _ports, recorder, _files = kit
    seen = []

    class Obs:
        def changed(self, db, scope, change):
            seen.append(change)

    counter = iter(range(10_000))
    full = TicketingPorts(
        people=People(),
        recorder=recorder,
        guard=NO_GUARD,
        observers=(Obs(),),
        next_number=lambda *_: f"N-{next(counter)}",
        link_kinds=(
            LinkKind("project", "Project"),
            LinkKind("customer", "Customer", "app"),
        ),
    )
    install_ticketing_ports(full)
    return full, recorder, seen


def test_import_keeps_ids_and_dates_and_says_nothing(app, tenant, wired):
    _, recorder, seen = wired
    scope = TenantScope(tenant)
    r = _record(
        opened_at=WHEN,
        people=(PersonRole("owner", uuid.uuid4()),),
        links=(
            LinkRef("project", ref_text="P-9"),
            LinkRef("customer", ref_id=uuid.uuid4()),
        ),
    )
    with tenant_session(app, tenant) as db:
        got = imports.import_ticket(db, scope=scope, record=r)
        db.refresh(row := db.get(TenantTicket, r.id))
        assert got == r.id == row.id and row.number == r.number
        assert (row.created_at, row.updated_at, row.resolved_at) == (WHEN, LATER, LATER)
        assert row.version == 1 and row.opener_kind == "import"
        c = imports.import_comment(
            db,
            scope=scope,
            record=ImportComment(uuid.uuid4(), r.id, "hello", False, WHEN),
        )
        assert db.get(TenantTicketComment, c).created_at == WHEN
        assert recorder.events == [] and recorder.audits == [] and seen == []
        # only the module's own link is stored; the app-held one lives with the app
        from dotmac_ticketing.models import TicketLinkRow

        assert [x.kind for x in db.scalars(select(TicketLinkRow))] == ["project"]
        db.rollback()


def test_unknown_author_stays_unknown(app, tenant, wired):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(db, scope=scope, record=_record())
        c = imports.import_comment(
            db, scope=scope, record=ImportComment(uuid.uuid4(), t, "x", False, WHEN)
        )
        row = db.get(TenantTicketComment, c)
        assert row.author_kind is None and row.author_id is None
        assert row.is_internal is False
        tk = db.get(TenantTicket, t)
        assert tk.requested_by_id is None and tk.assigned_to_id is None
        db.rollback()


def test_rerun_is_harmless_and_counted(app, tenant, wired):
    scope = TenantScope(tenant)
    r = _record()
    comment = ImportComment(uuid.uuid4(), r.id, "once", True, WHEN, STRANGER, "staff")
    change = ImportChange(uuid.uuid4(), r.id, "status", WHEN, "new", "open", order=1)
    rel_other = _record()
    rel = ImportRelation(r.id, rel_other.id, "related", WHEN)
    with tenant_session(app, tenant) as db:
        for _ in range(2):
            batch = imports.ImportBatch(scope)
            batch.ticket(db, r)
            batch.ticket(db, rel_other)
            batch.comment(db, comment)
            batch.change(db, change)
            batch.relation(db, rel)
            first = _ == 0
            assert batch.added.total() == (5 if first else 0)
            assert batch.already.total() == (0 if first else 5)
            assert not batch.refused
        assert db.scalar(select(func.count()).select_from(TenantTicketComment)) == 1
        # the sent line once, plus the one finish line the import wrote for each
        # of the two finished tickets (a rerun adds none)
        assert db.scalar(select(func.count()).select_from(TenantTicketChange)) == 3
        assert (
            db.scalar(
                select(func.count())
                .select_from(TenantTicketChange)
                .where(TenantTicketChange.id == change.id)
            )
            == 1
        )
        db.rollback()


def test_refusals_are_named_counted_and_write_nothing(app, tenant, wired):
    scope = TenantScope(tenant)
    good = _record()
    with tenant_session(app, tenant) as db:
        batch = imports.ImportBatch(scope)
        batch.ticket(db, good)
        batch.ticket(db, _record(id=good.id, number="OTHER-1"))  # id taken
        batch.ticket(db, _record(number=good.number))  # number taken
        batch.ticket(db, _record(title="  "))
        batch.ticket(db, _record(created_at=datetime(2024, 1, 1)))
        batch.ticket(db, _record(category_code="nope"))
        batch.ticket(db, _record(links=(LinkRef("mystery", ref_text="x"),)))
        batch.comment(db, ImportComment(uuid.uuid4(), uuid.uuid4(), "x", False, WHEN))
        batch.comment(db, ImportComment(uuid.uuid4(), good.id, " ", False, WHEN))
        batch.change(db, ImportChange(uuid.uuid4(), good.id, "", WHEN))
        batch.relation(db, ImportRelation(good.id, good.id, "related", WHEN))
        assert dict(batch.refused) == {
            ("ticket", "id_taken"): 1,
            ("ticket", "number_taken"): 1,
            ("ticket", "bad_title"): 1,
            ("ticket", "bad_time"): 1,
            ("ticket", "unknown_category"): 1,
            ("ticket", "unknown_link_kind"): 1,
            ("comment", "unknown_ticket"): 1,
            ("comment", "bad_body"): 1,
            ("change", "bad_field"): 1,
            ("relation", "bad_relation"): 1,
        }
        assert batch.added["ticket"] == 1
        assert db.scalar(select(func.count()).select_from(TenantTicket)) == 1
        with pytest.raises(imports.ImportRefused) as raised:
            imports.import_ticket(db, scope=scope, record=_record(title=""))
        assert raised.value.code in imports.REFUSALS
        db.rollback()


def test_a_known_category_is_kept(app, tenant, wired):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        cat = TicketCategory(tenant_id=tenant, code="fault", name="Fault")
        db.add(cat)
        db.flush()
        t = imports.import_ticket(
            db, scope=scope, record=_record(category_code="fault")
        )
        assert db.get(TenantTicket, t).category_id == cat.id
        db.rollback()


def test_confirmations_keep_their_rounds_and_refuse_a_second_open_one(
    app, tenant, wired
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(db, scope=scope, record=_record())
        batch = imports.ImportBatch(scope)
        batch.confirmation(
            db, ImportConfirmation(t, 1, "disputed", WHEN, LATER, "link")
        )
        batch.confirmation(db, ImportConfirmation(t, 2, "asked", LATER))
        batch.confirmation(db, ImportConfirmation(t, 3, "asked", LATER))
        batch.confirmation(
            db, ImportConfirmation(t, 1, "disputed", WHEN, LATER, "link")
        )
        batch.confirmation(db, ImportConfirmation(t, 2, "confirmed", LATER, LATER))
        assert dict(batch.added) == {"confirmation": 2}
        assert dict(batch.already) == {"confirmation": 1}
        assert dict(batch.refused) == {("confirmation", "second_open_round"): 1}
        # round 2 was answered in the source between two runs: differs, not refused
        assert batch.differs[("confirmation", "state")] == 1
        assert batch.differs[("confirmation", "settled_at")] == 1
        db.rollback()


def test_import_keeps_ids_and_dates_for_figures(app, tenant, wired):
    """An imported ticket with no history is judged by its dates."""
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        imports.import_ticket(
            db, scope=scope, record=_record()
        )  # opened WHEN, done LATER
        assert (
            reports.open_at(db, scope=scope, moment=datetime(2024, 5, 6, tzinfo=UTC))
            == 1
        )
        assert (
            reports.open_at(db, scope=scope, moment=datetime(2024, 5, 10, tzinfo=UTC))
            == 0
        )
        assert (
            reports.open_at(db, scope=scope, moment=datetime(2024, 5, 1, tzinfo=UTC))
            == 0
        )
        db.rollback()


def test_another_tenant_cannot_import_onto_these_ids(app, admin, tenant, wired):
    from ticketing_support import add_tenant

    other = add_tenant(admin, "imp-other")
    r = _record()
    with tenant_session(app, tenant) as db:
        imports.import_ticket(db, scope=TenantScope(tenant), record=r)
        db.commit()
    with tenant_session(app, other) as db:
        with pytest.raises(imports.ImportRefused):
            imports.import_comment(
                db,
                scope=TenantScope(other),
                record=ImportComment(uuid.uuid4(), r.id, "x", False, WHEN),
            )


# -- review points and the move tool's extra fields ---------------------------


def test_a_bad_record_is_named_and_the_batch_goes_on(app, tenant, wired):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        batch = imports.ImportBatch(scope)
        batch.ticket(db, _record(number=None))
        batch.ticket(db, _record(number="N" * 51))
        batch.ticket(db, _record(title="x" * 300))
        good = _record(number="N" * 50)
        assert batch.ticket(db, good) == good.id
        refused = {code for (_, code) in batch.refused}
        assert {"no_number", "bad_number"} <= refused or "bad_length" in refused
        assert sum(batch.refused.values()) == 3
        assert batch.added["ticket"] == 1
        db.rollback()


def test_kept_fields_finishes_and_a_changed_rerun_says_differs(app, tenant, wired):
    scope = TenantScope(tenant)
    opener = uuid.uuid4()
    r = _record(
        description_internal=False,
        contact_name="A B",
        contact_email="a@example.test",
        contact_phone="000",
        contact_address="1 Example Road",
        resolution_text="replaced",
        opened_by_id=opener,
        opener_kind="customer",
        close_count=2,
    )
    with tenant_session(app, tenant) as db:
        imports.import_ticket(db, scope=scope, record=r)
        row = db.get(TenantTicket, r.id)
        db.refresh(row)
        assert row.description_internal is False and row.contact_name == "A B"
        assert row.resolution_text == "replaced" and row.opened_by_id == opener
        assert row.opener_kind == "customer" and row.close_count == 2
        batch = imports.ImportBatch(scope)
        batch.ticket(db, r)
        assert batch.already["ticket"] == 1
        from dataclasses import replace

        batch.ticket(db, replace(r, resolution_text="other"))
        assert batch.differs[("ticket", "resolution_text")] == 1
        db.refresh(row)
        assert row.resolution_text == "replaced"  # never overwritten
        db.rollback()


def test_comment_marks_mentions_and_confirmation_link_are_kept(app, tenant, wired):
    import hashlib

    from dotmac_ticketing.contracts import ImportMention

    scope = TenantScope(tenant)
    r = _record()
    digest = hashlib.sha256(b"sent-earlier").hexdigest()
    gone = uuid.uuid4()
    with tenant_session(app, tenant) as db:
        imports.import_ticket(db, scope=scope, record=r)
        cid = imports.import_comment(
            db,
            scope=scope,
            record=ImportComment(
                uuid.uuid4(), r.id, "text", False, WHEN, edited_at=LATER,
                deleted_at=LATER, author_code="Staff-1",
            ),
        )  # fmt: skip
        batch = imports.ImportBatch(scope)
        batch.comment(db, ImportComment(uuid.uuid4(), r.id, " ", False, WHEN))
        assert batch.refused[("comment", "bad_body")] == 1
        c = db.get(TenantTicketComment, cid)
        assert c.edited_at == LATER and c.deleted_at == LATER
        imports.import_mention(
            db,
            scope=scope,
            record=ImportMention(cid, r.id, WHEN, person_id=gone, removed_at=LATER),
        )
        imports.import_confirmation(
            db,
            scope=scope,
            record=ImportConfirmation(
                r.id, 1, "asked", WHEN, token_digest=digest,
                token_expires_at=LATER, token_opened_at=WHEN,
            ),
        )  # fmt: skip
        from dotmac_ticketing.models import TicketConfirmation

        row = db.scalar(select(TicketConfirmation))
        assert row.token_digest == digest and row.token_opened_at == WHEN
        db.rollback()


def test_a_rerun_with_any_changed_source_field_says_differs(app, tenant, wired):
    from dataclasses import replace

    scope = TenantScope(tenant)
    other = uuid.uuid4()
    base = _record(
        requester_email="a@example.test", tags=("a",), opened_at=WHEN,
        people=(PersonRole("owner", uuid.uuid4()),),
        links=(LinkRef("project", ref_text="P-1"),),
        opener_kind="staff", opened_by_id=other,
    )  # fmt: skip
    changes = {
        "tags": ("b",),
        "opened_at": WHEN.replace(year=2023),
        "created_at": WHEN.replace(year=2023),
        "updated_at": WHEN.replace(year=2023),
        "links": (LinkRef("project", ref_text="P-2"),),
        "people": (PersonRole("owner", uuid.uuid4()),),
        "opener_kind": "customer",
        "opened_by_id": uuid.uuid4(),
    }
    with tenant_session(app, tenant) as db:
        imports.import_ticket(db, scope=scope, record=base)
        silent = []
        for name, value in changes.items():
            batch = imports.ImportBatch(scope)
            batch.ticket(db, replace(base, **{name: value}))
            if not any(k[1] == name for k in batch.differs):
                silent.append(name)
        assert not silent, silent
        # comment and change records say the same
        comment = ImportComment(
            uuid.uuid4(), base.id, "x", True, WHEN, author_email="a@example.test"
        )
        imports.import_comment(db, scope=scope, record=comment)
        batch = imports.ImportBatch(scope)
        batch.comment(
            db, replace(comment, created_at=LATER, author_email="b@example.test")
        )
        assert {k[1] for k in batch.differs} == {"created_at", "author_email"}
        change = ImportChange(
            uuid.uuid4(), base.id, "status", WHEN, "open", "closed", "r", order=1
        )
        imports.import_change(db, scope=scope, record=change)
        batch = imports.ImportBatch(scope)
        batch.change(db, replace(change, reason="q", actor_id=other))
        assert {k[1] for k in batch.differs} == {"reason", "actor_id"}
        db.rollback()


def test_what_no_column_can_hold_is_a_named_refusal_not_a_broken_batch(
    app, tenant, wired
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = imports.import_ticket(db, scope=scope, record=_record())
        batch = imports.ImportBatch(scope)
        batch.comment(db, ImportComment(uuid.uuid4(), t, "a\x00b", False, WHEN))
        batch.ticket(db, _record(title="a\x00b"))
        batch.comment(db, ImportComment(uuid.uuid4(), t, None, False, WHEN))  # type: ignore[arg-type]
        batch.change(db, ImportChange(uuid.uuid4(), t, None, WHEN))  # type: ignore[arg-type]
        batch.ticket(db, _record(close_count=3_000_000_000))
        batch.confirmation(
            db, ImportConfirmation(t, 3_000_000_000, "confirmed", WHEN, WHEN)
        )
        batch.confirmation(db, ImportConfirmation(t, 7, "confirmed", LATER, WHEN))
        batch.confirmation(
            db, ImportConfirmation(t, 8, "confirmed", WHEN, LATER, "portal")
        )
        assert sum(batch.refused.values()) == 8, dict(batch.refused)
        assert batch.added.total() == 0
        db.execute(
            select(func.count()).select_from(TenantTicket)
        ).scalar()  # still usable
        db.rollback()


def test_links_held_by_the_application_are_counted_not_added(app, tenant, wired):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        batch = imports.ImportBatch(scope)
        batch.ticket(
            db,
            _record(
                links=(
                    LinkRef("project", ref_text="P-9"),
                    LinkRef("customer", ref_id=uuid.uuid4()),
                )
            ),
        )
        assert batch.added["ticket"] == 1
        assert dict(batch.held_elsewhere) == {"customer": 1}
        db.rollback()


@pytest.mark.parametrize(
    ("same_id", "code"), [(False, "number_taken"), (True, "id_taken")]
)
def test_a_ticket_the_reader_cannot_see_is_still_refused_by_name(
    admin, app, tenant, wired, same_id, code
):
    """A ticket in the recycle bin is hidden by a row policy, so the look-ups
    miss it and only the unique rules remain."""
    scope = TenantScope(tenant)
    mark = f"HID-{uuid.uuid4().hex[:6]}"
    first = _record(number=mark, title=mark)
    with tenant_session(app, tenant) as db:
        imports.import_ticket(db, scope=scope, record=first)
        db.commit()
    table = TenantTicket.__table__
    name = f"{table.schema}.{table.name}"
    with admin.begin() as connection:
        connection.execute(
            text(
                f"CREATE POLICY hide_one ON {name} AS RESTRICTIVE FOR SELECT "
                f"USING (title <> '{mark}')"
            )
        )
    try:
        again = _record(number=first.number, **({"id": first.id} if same_id else {}))
        with tenant_session(app, tenant) as db:
            with pytest.raises(imports.ImportRefused) as refused:
                imports.import_ticket(db, scope=scope, record=again)
            assert refused.value.code == code
            db.rollback()
    finally:
        with admin.begin() as connection:
            connection.execute(text(f"DROP POLICY hide_one ON {name}"))
