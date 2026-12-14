"""Real-migration canaries for the posting-intake tables (ac_0005).

Run on hosted CI against PostgreSQL: the immutability, terminal-state, grant and
RLS properties are database properties, not model properties.
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from tests.test_accounting_posted_content import (
    ACCOUNTING_VERSIONS,
    NOW,
    _config,
    _context,
    _seed,
    database,
    migrated_finance,
)

__all__ = ["database", "migrated_finance"]

ROW = (
    "INSERT INTO mod_accounting.posting_intake_rows (id,tenant_id,owner,"
    "document_kind,document_id,version,source_fingerprint,consequence_digest,"
    "partition_key,sequence,occurred_at,committed_at,business_date,currency,"
    "minor_units,disposition,payload,state,waiting_reason,refusal_reason,"
    "resolved_at) VALUES (:id,:t,:o,:k,:d,:v,:fp,:cd,'p','[\"1\"]'::jsonb,"
    "now(),now(),current_date,'NGN',2,'post','{}'::jsonb,:s,:w,:r,"
    "CASE WHEN CAST(:term AS boolean) THEN now() END)"
)


def _insert(
    conn: Connection,
    tenant: uuid.UUID,
    *,
    document: str = "source",
    owner: str = "test",
    kind: str = "journal",
    state: str = "received",
    waiting: str | None = None,
    refusal: str | None = None,
    fingerprint: str = "a" * 64,
) -> uuid.UUID:
    row = uuid.uuid4()
    conn.execute(
        text(ROW),
        {
            "id": row,
            "t": tenant,
            "o": owner,
            "k": kind,
            "d": document,
            "v": "1",
            "fp": fingerprint,
            "cd": "b" * 64,
            "s": state,
            "term": state in {"posted", "no_posting", "refused"},
            "w": waiting,
            "r": refusal,
        },
    )
    return row


def _fails(engine, statement: str, params: dict, match: str | None = None) -> None:
    with engine.connect() as conn:
        with pytest.raises(DBAPIError, match=match):
            with conn.begin():
                conn.execute(text(statement), params)


def test_rows_are_never_deleted_and_evidence_is_immutable(migrated_finance) -> None:
    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=True).tenant
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        row = _insert(conn, tenant)
    _fails(
        engine,
        "DELETE FROM mod_accounting.posting_intake_rows WHERE id=:i",
        {"i": row},
        "never deleted",
    )
    for column, value in (
        ("consequence_digest", "'" + "c" * 64 + "'"),
        ("document_id", "'other'"),
        ("payload", "'{\"x\": 1}'::jsonb"),
        ("business_date", "current_date + 1"),
    ):
        _fails(
            engine,
            f"UPDATE mod_accounting.posting_intake_rows SET {column}={value} "  # noqa: S608
            "WHERE id=:i",
            {"i": row},
            "immutable",
        )
    engine.dispose()


def test_state_machine_terminal_states_and_forward_only_waiting(
    migrated_finance,
) -> None:
    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=True).tenant
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        row = _insert(conn, tenant, document="w1")
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_rows SET state='waiting',"
                "waiting_reason='account_unmapped' WHERE id=:i"
            ),
            {"i": row},
        )
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_rows SET state='received',"
        "waiting_reason=NULL WHERE id=:i",
        {"i": row},
        "back to received",
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_rows SET state='refused',"
                "waiting_reason=NULL,refusal_reason='unbalanced',resolved_at=now() "
                "WHERE id=:i"
            ),
            {"i": row},
        )
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_rows SET state='received',"
        "refusal_reason=NULL,resolved_at=NULL WHERE id=:i",
        {"i": row},
        "terminal",
    )
    # rows may be created received or refused only
    for state, kwargs in (
        ("no_posting", {}),
        ("waiting", {"waiting": "account_unmapped"}),
    ):
        with engine.connect() as conn, pytest.raises(DBAPIError, match="created"):
            with conn.begin():
                _insert(conn, tenant, document=f"x-{state}", state=state, **kwargs)
    with engine.begin() as conn:
        for index, reason in enumerate(
            (
                "undeclared_role",
                "role_key_mismatch",
                "negation_mismatch",
                "currency_inconsistent",
            )
        ):
            _insert(conn, tenant, document=f"r{index}", state="refused", refusal=reason)
    engine.dispose()


def test_posted_only_against_its_own_posted_journal(migrated_finance) -> None:
    admin_url, _ = migrated_finance
    tenant = _seed(
        admin_url, posted=True
    ).tenant  # posted journal test/journal/source/1
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        wrong = _insert(conn, tenant, document="not-the-journal")
        own = _insert(conn, tenant, document="source")
        draft = _insert(conn, tenant, document="draft")
    posted = (
        "UPDATE mod_accounting.posting_intake_rows SET state='posted',"
        "journal_id=(SELECT id FROM mod_accounting.journal_entries "
        "WHERE source_document_id=:j),resolved_at=now() WHERE id=:i"
    )
    _fails(engine, posted, {"i": wrong, "j": "source"}, "own posted journal")
    _fails(engine, posted, {"i": draft, "j": "draft"}, "own posted journal")  # DRAFT
    with engine.begin() as conn:
        conn.execute(text(posted), {"i": own, "j": "source"})
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_rows SET state='no_posting',"
        "journal_id=NULL WHERE id=:i",
        {"i": own},
    )
    engine.dispose()


def test_posted_binds_the_source_fingerprint(migrated_finance) -> None:
    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=True).tenant
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        # same identity as the posted journal, but a different fact digest
        other = _insert(conn, tenant, document="source", fingerprint="f" * 64)
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_rows SET state='posted',"
        "journal_id=(SELECT id FROM mod_accounting.journal_entries "
        "WHERE source_document_id='source'),resolved_at=now() WHERE id=:i",
        {"i": other},
        "own posted journal",
    )
    engine.dispose()


def test_check_constraints_and_source_identity(migrated_finance) -> None:
    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=True).tenant
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        _insert(conn, tenant, document="dup")
    with engine.connect() as conn, pytest.raises(DBAPIError, match="source_identity"):
        with conn.begin():
            _insert(conn, tenant, document="dup")
    with (
        engine.connect() as conn,
        pytest.raises(DBAPIError, match="posting_intake_rows_waiting"),
    ):
        with conn.begin():
            _insert(conn, tenant, document="bad", state="received", waiting="x")
    engine.dispose()


def test_runtime_role_grants_and_tenant_isolation(migrated_finance) -> None:
    admin_url, app_url = migrated_finance
    first = _seed(admin_url, posted=True).tenant
    second = _seed(admin_url, posted=True).tenant
    app = create_engine(app_url)
    with app.connect() as conn, conn.begin():
        _context(conn, first)
        row = _insert(conn, first, document="app-row")
    with app.connect() as conn, conn.begin():
        _context(conn, second)
        assert (
            conn.scalar(text("SELECT count(*) FROM mod_accounting.posting_intake_rows"))
            == 0
        )
    with app.connect() as conn, conn.begin():
        _context(conn, first)
        # the state columns are updatable by the runtime role
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_rows SET state='waiting',"
                "waiting_reason='period_not_open',attempts=1 WHERE id=:i"
            ),
            {"i": row},
        )
    for statement in (
        "UPDATE mod_accounting.posting_intake_rows SET payload='{}'::jsonb "
        "WHERE id=:i",
        "UPDATE mod_accounting.posting_intake_rows SET consequence_digest="
        "'dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd' "
        "WHERE id=:i",
        "DELETE FROM mod_accounting.posting_intake_rows WHERE id=:i",
    ):
        with app.connect() as conn, pytest.raises(DBAPIError):
            with conn.begin():
                _context(conn, first)
                conn.execute(text(statement), {"i": row})
    app.dispose()


def test_windows_are_never_deleted_and_reconciled_summary_is_immutable(
    migrated_finance,
) -> None:
    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=True).tenant
    engine = create_engine(admin_url)
    window = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO mod_accounting.posting_intake_windows (id,tenant_id,"
                "owner,window_date,intake_count,intake_digest) VALUES "
                "(:i,:t,'test',current_date,2,:d)"
            ),
            {"i": window, "t": tenant, "d": "e" * 64},
        )
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_windows SET state='reconciled',"
                "producer_count=2,producer_digest=:d,reconciled_at=now() WHERE id=:i"
            ),
            {"i": window, "d": "e" * 64},
        )
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_windows SET "
                "last_checked_at=now() WHERE id=:i"
            ),
            {"i": window},
        )
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_windows SET intake_count=3 WHERE id=:i",
        {"i": window},
        "reconciled window",
    )
    # a back-dated fact lands in the reconciled day: the difference is recorded
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_windows SET state='mismatch',"
        "intake_count=2 WHERE id=:i",  # sides still equal: not a mismatch
        {"i": window},
        "reconciled window",
    )
    # the opposite case: the producer re-summarises a day the intake never
    # completed (a lost delivery); the producer side changes, reconciled_at stays
    producer_side = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO mod_accounting.posting_intake_windows (id,tenant_id,"
                "owner,window_date,intake_count,intake_digest,state,producer_count,"
                "producer_digest,reconciled_at) VALUES (:i,:t,'test',"
                "current_date - 2,2,:d,'reconciled',2,:d,now())"
            ),
            {"i": producer_side, "t": tenant, "d": "e" * 64},
        )
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_windows SET state='mismatch',"
        "producer_count=2 WHERE id=:i",  # nothing differs: not a mismatch
        {"i": producer_side},
        "reconciled window",
    )
    _fails(
        engine,
        "UPDATE mod_accounting.posting_intake_windows SET state='mismatch',"
        "producer_count=3,reconciled_at=now() + interval '1 day' WHERE id=:i",
        {"i": producer_side},
        "reconciled window",
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_windows SET state='mismatch',"
                "producer_count=3,producer_digest=:d WHERE id=:i"
            ),
            {"i": producer_side, "d": "8" * 64},
        )
        assert (
            conn.scalar(
                text(
                    "SELECT reconciled_at IS NOT NULL AND state='mismatch' "
                    "FROM mod_accounting.posting_intake_windows WHERE id=:i"
                ),
                {"i": producer_side},
            )
            is True
        )
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_windows SET state='mismatch',"
                "intake_count=3,intake_digest=:d WHERE id=:i"
            ),
            {"i": window, "d": "9" * 64},
        )
        # a mismatch is not terminal: it can be re-opened
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_intake_windows SET state='open' "
                "WHERE id=:i"
            ),
            {"i": window},
        )
    _fails(
        engine,
        "DELETE FROM mod_accounting.posting_intake_windows WHERE id=:i",
        {"i": window},
        "never deleted",
    )
    # a window cannot be marked reconciled while the two sides differ
    _fails(
        engine,
        "INSERT INTO mod_accounting.posting_intake_windows (id,tenant_id,owner,"
        "window_date,intake_count,intake_digest,state,producer_count,"
        "producer_digest,reconciled_at) VALUES (gen_random_uuid(),:t,'test',"
        "current_date - 1,2,:d,'reconciled',3,:d,now())",
        {"t": tenant, "d": "e" * 64},
        "reconciled_equal",
    )
    engine.dispose()


def test_downgrade_refuses_with_evidence_and_is_clean_without(
    database, monkeypatch
) -> None:
    from alembic import command

    _, admin_url, _ = database
    monkeypatch.setenv("MIGRATION_DATABASE_URL", admin_url)
    config = _config(ACCOUNTING_VERSIONS)
    command.upgrade(config, "heads")
    command.downgrade(config, "ac_0004_account_maintenance")
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        assert conn.scalar(
            text("SELECT to_regclass('mod_accounting.posting_intake_rows') IS NULL")
        )
    command.upgrade(config, "heads")
    tenant = _seed(admin_url, posted=False).tenant
    with engine.begin() as conn:
        _insert(conn, tenant, document="evidence")
    with pytest.raises(RuntimeError, match="cannot downgrade ac_0005"):
        command.downgrade(config, "ac_0004_account_maintenance")
    engine.dispose()


# ---- A2 additions: reversal guard, opening seals, conflicts --------------------------

NEGATION_ROW = (
    "INSERT INTO mod_accounting.posting_intake_rows (id,tenant_id,owner,"
    "document_kind,document_id,version,source_fingerprint,consequence_digest,"
    "partition_key,sequence,occurred_at,committed_at,business_date,currency,"
    "minor_units,disposition,reverses_owner,reverses_document_kind,"
    "reverses_document_id,reverses_version,exact_negation,payload) VALUES "
    "(:id,:t,'test','journal',:d,'1',:fp,:cd,'p','[\"1\"]'::jsonb,now(),now(),"
    "current_date,'NGN',2,'post','test','journal','source','1',true,"
    "CAST(:payload AS jsonb))"
)
POST_AGAINST = (
    "UPDATE mod_accounting.posting_intake_rows SET state='posted',"
    "journal_id=CAST(:j AS uuid),resolved_at=now() WHERE id=:i"
)


def test_exact_negation_posts_only_against_the_reversal_of_its_predecessor(
    migrated_finance,
) -> None:
    from dotmac_accounting.contracts import ReverseJournal
    from dotmac_accounting.service import reverse_journal
    from dotmac_kernel.cache import TenantScope
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=True).tenant  # test/journal/source/1 = "a"*64
    engine = create_engine(admin_url)
    with Session(engine) as db, db.begin():
        original = db.scalar(
            text(
                "SELECT id FROM mod_accounting.journal_entries "
                "WHERE source_document_id='source'"
            )
        )
        reversal = reverse_journal(
            db,
            scope=TenantScope(tenant),
            command=ReverseJournal(
                journal_id=original,
                number="REV-1",
                posting_date=NOW.date(),
                reason="negation",
                approval_reference="posting_negation",
                reversed_by="test",
            ),
            idempotency_key="rev-1",
            idempotency_expires_at=None,
            reversed_at=NOW,
        )
        reversal_id = reversal.id
    good = {"reverses": {"fingerprint": "a" * 64}}
    bad = {"reverses": {"fingerprint": "b" * 64}}
    with engine.begin() as conn:
        rows = {}
        for name, payload in (("good", good), ("bad", bad), ("own", good)):
            rows[name] = uuid.uuid4()
            conn.execute(
                text(NEGATION_ROW),
                {
                    "id": rows[name],
                    "t": tenant,
                    "d": f"neg-{name}",
                    "fp": "c" * 64,
                    "cd": "d" * 64,
                    "payload": json.dumps(payload),
                },
            )
    # a different fact digest in the reverses statement: not the predecessor
    _fails(
        engine, POST_AGAINST, {"i": rows["bad"], "j": str(reversal_id)}, "own posted"
    )
    # the predecessor's own journal is not the reversal journal
    _fails(engine, POST_AGAINST, {"i": rows["own"], "j": str(original)}, "own posted")
    with engine.begin() as conn:
        conn.execute(text(POST_AGAINST), {"i": rows["good"], "j": str(reversal_id)})
    # a non-negation row can never use that route
    with engine.begin() as conn:
        plain = _insert(conn, tenant, document="plain-post")
    _fails(engine, POST_AGAINST, {"i": plain, "j": str(reversal_id)}, "own posted")
    engine.dispose()


SEAL = (
    "INSERT INTO mod_accounting.posting_opening_seals (id,tenant_id,owner,"
    "window_ref,sealed_at,producer_count,producer_digest,held_partition_keys,"
    "state,intake_count,intake_digest) VALUES (:id,:t,'test',:w,"
    "now(),2,:d,CAST(:held AS jsonb),'open',0,:id2)"
)
RECONCILE = (
    "UPDATE mod_accounting.posting_opening_seals SET state='reconciled',"
    "intake_count=:c,reconciled_at=now() WHERE id=:i"
)


def test_opening_seals_keep_their_evidence_and_reconciled_summary(
    migrated_finance,
) -> None:
    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=False).tenant
    engine = create_engine(admin_url)
    digest = "e" * 64
    seal = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(SEAL),
            {
                "id": seal,
                "t": tenant,
                "w": "w1",
                "d": digest,
                "held": '["a"]',
                "id2": digest,
            },
        )
        conn.execute(text(RECONCILE), {"c": 2, "i": seal})
    _fails(
        engine,
        "DELETE FROM mod_accounting.posting_opening_seals WHERE id=:i",
        {"i": seal},
        "never deleted",
    )
    for column, value in (
        ("producer_count", "3"),
        ("held_partition_keys", "'[\"b\"]'::jsonb"),
        ("sealed_at", "now() + interval '1 day'"),
    ):
        _fails(
            engine,
            f"UPDATE mod_accounting.posting_opening_seals SET {column}={value} "  # noqa: S608
            "WHERE id=:i",
            {"i": seal},
            "immutable",
        )
    # a reconciled seal cannot change its intake side while staying reconciled
    _fails(
        engine,
        "UPDATE mod_accounting.posting_opening_seals SET intake_count=3 WHERE id=:i",
        {"i": seal},
        "reconciled summary is immutable",
    )
    with engine.begin() as conn:  # it may fall to mismatch (a late pre_seal row)
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_opening_seals SET state='mismatch',"
                "intake_count=3 WHERE id=:i"
            ),
            {"i": seal},
        )
    with engine.begin() as conn:  # and heal when the sides agree again
        conn.execute(
            text(
                "UPDATE mod_accounting.posting_opening_seals SET state='reconciled',"
                "intake_count=2,reconciled_at=now() WHERE id=:i"
            ),
            {"i": seal},
        )
    other = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(SEAL),
            {
                "id": other,
                "t": tenant,
                "w": "w2",
                "d": digest,
                "held": "[]",
                "id2": digest,
            },
        )
    # reconciled only when both sides are equal
    _fails(engine, RECONCILE, {"c": 1, "i": other}, "reconciled_equal")
    # a seal is created open with an empty intake side (no forged reconciliation)
    _fails(
        engine,
        "INSERT INTO mod_accounting.posting_opening_seals (id,tenant_id,owner,"
        "window_ref,sealed_at,producer_count,producer_digest,held_partition_keys,"
        "state,intake_count,intake_digest,reconciled_at) VALUES (:id,:t,'test','w3',"
        "now(),2,:d,'[]'::jsonb,'reconciled',2,:d,now())",
        {"id": uuid.uuid4(), "t": tenant, "d": digest},
        "created open",
    )
    engine.dispose()


def test_two_rows_can_never_bind_the_same_posted_journal(migrated_finance) -> None:
    from dotmac_accounting.contracts import ReverseJournal
    from dotmac_accounting.service import reverse_journal
    from dotmac_kernel.cache import TenantScope
    from sqlalchemy.orm import Session

    admin_url, _ = migrated_finance
    tenant = _seed(admin_url, posted=True).tenant
    engine = create_engine(admin_url)
    with Session(engine) as db, db.begin():
        original = db.scalar(
            text(
                "SELECT id FROM mod_accounting.journal_entries "
                "WHERE source_document_id='source'"
            )
        )
        reversal_id = reverse_journal(
            db,
            scope=TenantScope(tenant),
            command=ReverseJournal(
                journal_id=original,
                number="REV-2",
                posting_date=NOW.date(),
                reason="negation",
                approval_reference="posting_negation",
                reversed_by="test",
            ),
            idempotency_key="rev-2",
            idempotency_expires_at=None,
            reversed_at=NOW,
        ).id
    payload = json.dumps({"reverses": {"fingerprint": "a" * 64}})
    rows = []
    with engine.begin() as conn:
        for name in ("one", "two"):  # two negations naming the SAME predecessor
            rows.append(uuid.uuid4())
            conn.execute(
                text(NEGATION_ROW),
                {
                    "id": rows[-1],
                    "t": tenant,
                    "d": f"neg-{name}",
                    "fp": "c" * 64,
                    "cd": "d" * 64,
                    "payload": payload,
                },
            )
    with engine.begin() as conn:
        conn.execute(text(POST_AGAINST), {"i": rows[0], "j": str(reversal_id)})
    # each row passes the posted-guard arm on its own; the partial unique index
    # is what stops a second row from binding the same reversal journal
    _fails(
        engine,
        POST_AGAINST,
        {"i": rows[1], "j": str(reversal_id)},
        "uq_posting_intake_rows_posted_journal",
    )
    engine.dispose()


def test_conflicts_are_append_only_and_isolated(migrated_finance) -> None:
    admin_url, app_url = migrated_finance
    first = _seed(admin_url, posted=False).tenant
    second = _seed(admin_url, posted=False).tenant
    insert = (
        "INSERT INTO mod_accounting.posting_intake_conflicts (id,tenant_id,owner,"
        "subject_kind,document_kind,document_id,version,existing_digest,"
        "received_digest) VALUES (:id,:t,'test','consequence','journal','d','1',"
        ":e,:r)"
    )
    app = create_engine(app_url)
    conflict = uuid.uuid4()
    with app.connect() as conn, conn.begin():
        _context(conn, first)
        conn.execute(
            text(insert),
            {"id": conflict, "t": first, "e": "a" * 64, "r": "b" * 64},
        )
    with app.connect() as conn, conn.begin():
        _context(conn, second)
        assert (
            conn.scalar(
                text("SELECT count(*) FROM mod_accounting.posting_intake_conflicts")
            )
            == 0
        )
    with app.connect() as conn, pytest.raises(DBAPIError):  # same subject + digest
        with conn.begin():
            _context(conn, first)
            conn.execute(
                text(insert),
                {"id": uuid.uuid4(), "t": first, "e": "a" * 64, "r": "b" * 64},
            )
    for statement in (
        "UPDATE mod_accounting.posting_intake_conflicts SET owner='x' WHERE id=:i",
        "DELETE FROM mod_accounting.posting_intake_conflicts WHERE id=:i",
    ):
        with app.connect() as conn, pytest.raises(DBAPIError):
            with conn.begin():
                _context(conn, first)
                conn.execute(text(statement), {"i": conflict})
    app.dispose()
    admin = create_engine(admin_url)
    _fails(
        admin,
        "UPDATE mod_accounting.posting_intake_conflicts SET owner='x' WHERE id=:i",
        {"i": conflict},
        "append-only",
    )
    admin.dispose()
