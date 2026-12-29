"""Hosted canaries for source-derived curriculum/reading storage.

Uses the real migrated Kernel + learning fixture, never metadata.create_all.
Academy 096 has SIMPLE chapter FKs for reads/bookmarks/notes. RLS isolates
rows by their own tenant; these source FKs do not prove tenant alignment.
"""

from __future__ import annotations

import importlib
import uuid

import pytest
from dotmac_learning.curriculum_models import CURRICULUM_MODELS
from sqlalchemy import (
    bindparam,
    column,
    create_engine,
    func,
    inspect,
    select,
    table,
    text,
)
from sqlalchemy.exc import DBAPIError

from tests import test_learning_catalog as learning_catalog_fixtures
from tests.test_learning_catalog import (
    ALL_TABLES,
    _course,
    _foreign_keys,
    _refused,
    _scope,
    _tenant,
)
from tests.test_learning_catalog import (
    TABLES as FIRST_TABLES,
)

learning_database = learning_catalog_fixtures.learning_database

TABLES = (
    "chapters",
    "question_banks",
    "questions",
    "chapter_reads",
    "subtopic_reads",
    "chapter_bookmarks",
    "chapter_notes",
)
# Closed source-owned relations without ORM client defaults: database defaults
# remain under test, and callers cannot supply arbitrary relation identifiers.
RELATIONS = {
    model.__tablename__: table(
        model.__tablename__,
        *(column(name) for name in model.__table__.c.keys()),
        schema="mod_learning",
    )
    for model in CURRICULUM_MODELS
}
FK_ORACLE = {
    "chapters": {
        (("tenant_id", "course_id"), "mod_learning", "courses", ("tenant_id", "id"))
    },
    "question_banks": {
        (
            ("tenant_id", "current_version_id"),
            "mod_learning",
            "question_bank_versions",
            ("tenant_id", "id"),
        )
    },
    "questions": {
        (
            ("tenant_id", "bank_id"),
            "mod_learning",
            "question_banks",
            ("tenant_id", "id"),
        ),
        (
            ("tenant_id", "bank_version_id"),
            "mod_learning",
            "question_bank_versions",
            ("tenant_id", "id"),
        ),
    },
    "question_bank_versions": {
        (
            ("tenant_id", "bank_id"),
            "mod_learning",
            "question_banks",
            ("tenant_id", "id"),
        )
    },
    # lr_0019: each names the lesson or course with its company.
    "chapter_reads": {
        (("tenant_id", "chapter_id"), "mod_learning", "chapters", ("tenant_id", "id")),
    },
    "subtopic_reads": {
        (("tenant_id", "chapter_id"), "mod_learning", "chapters", ("tenant_id", "id")),
    },
    "chapter_bookmarks": {
        (("tenant_id", "course_id"), "mod_learning", "courses", ("tenant_id", "id")),
        (("tenant_id", "chapter_id"), "mod_learning", "chapters", ("tenant_id", "id")),
    },
    "chapter_notes": {
        (("tenant_id", "course_id"), "mod_learning", "courses", ("tenant_id", "id")),
        (("tenant_id", "chapter_id"), "mod_learning", "chapters", ("tenant_id", "id")),
    },
}
UNIQUE_ORACLE = {
    "chapters": {("tenant_id", "id")},
    "question_banks": {("tenant_id", "id")},
    "questions": {("tenant_id", "bank_version_id", "ext_id")},
    "question_bank_versions": {
        ("tenant_id", "id"),
        ("tenant_id", "bank_id", "version_no"),
    },
    "chapter_reads": {("tenant_id", "person_id", "chapter_id")},
    "subtopic_reads": {("tenant_id", "person_id", "chapter_id", "subtopic_slug")},
    "chapter_bookmarks": {("tenant_id", "person_id", "chapter_id")},
    "chapter_notes": {("tenant_id", "person_id", "chapter_id")},
}
INDEX_ORACLE = {
    "chapters": {"tenant_id", "course_id"},
    "question_banks": {"tenant_id", "course_id", "current_version_id"},
    "questions": {"tenant_id", "bank_id", "bank_version_id"},
    "question_bank_versions": {"tenant_id", "bank_id"},
    "chapter_reads": {"tenant_id", "person_id", "chapter_id"},
    "subtopic_reads": {"tenant_id", "person_id", "chapter_id"},
    "chapter_bookmarks": {"tenant_id", "person_id", "course_id", "chapter_id"},
    "chapter_notes": {"tenant_id", "person_id", "course_id", "chapter_id"},
}
# lr_0010 unique indexes that do not follow the ix_<table>_<column> shape.
INDEX_EXTRA_ORACLE = {
    # lr_0018: a number is unique among live lessons only.
    "chapters": {
        ("uq_chapters_live_course_number", ("tenant_id", "course_id", "number"))
    },
    "question_banks": {
        (
            "uq_question_banks_natural_key",
            ("tenant_id", "course_id", "chapter_number", "kind"),
        )
    },
    "question_bank_versions": {
        ("uq_question_bank_versions_one_draft", ("tenant_id", "bank_id"))
    },
}
# The questions -> bank-version FK is RESTRICT (published history cannot
# be cascade-deleted) and the question_banks current-version FK is
# NO ACTION (None; lr_0010/ORM declare no ON DELETE clause); every other
# curriculum FK is CASCADE.
FK_DELETE_RULE_ORACLE = {
    ("questions", ("tenant_id", "bank_version_id")): "RESTRICT",
    ("question_banks", ("tenant_id", "current_version_id")): None,
}
# lr_0018: the one restrictive policy each of these has beside the tenant's.
EXTRA_POLICY_ORACLE = {
    "chapters": "chapters_hide_deleted",
    "chapter_reads": "chapter_reads_follows_chapter_id",
    "subtopic_reads": "subtopic_reads_follows_chapter_id",
    "chapter_bookmarks": "chapter_bookmarks_follows_chapter_id",
    "chapter_notes": "chapter_notes_follows_chapter_id",
}
# PostgreSQL format_type, nullability, default expression. Identity/timestamps
# are checked separately; these are literal source DDL values, not ORM output.
COLUMN_ORACLE = {
    "chapters": {
        "course_id": ("uuid", False, None),
        "number": ("integer", False, None),
        "title": ("character varying(200)", False, None),
        "part": ("character varying(20)", False, "''::character varying"),
        "body_html": ("text", False, "''::text"),
        "body_md": ("text", False, "''::text"),
        "source_hash": ("character varying(64)", False, "''::character varying"),
        "order_index": ("integer", False, "0"),
        "deleted_at": ("timestamp with time zone", True, None),
        "bin_entry_id": ("uuid", True, None),
    },
    "question_banks": {
        "course_id": ("uuid", False, None),
        "current_version_id": ("uuid", True, None),
        "chapter_number": ("integer", True, None),
        "kind": ("character varying(10)", False, None),
        "version": ("integer", False, "1"),
    },
    "questions": {
        "bank_id": ("uuid", False, None),
        "bank_version_id": ("uuid", True, None),
        "ext_id": ("character varying(60)", False, None),
        "stem": ("text", False, None),
        "type": ("character varying(12)", False, None),
        "options": ("jsonb", False, "'[]'::jsonb"),
        "correct": ("jsonb", False, "'[]'::jsonb"),
        "rubric_category": ("character varying(12)", False, None),
        "category": ("character varying(40)", True, None),
        "explanation": ("text", False, "''::text"),
        "weight": ("integer", False, "1"),
    },
    "question_bank_versions": {
        "bank_id": ("uuid", False, None),
        "version_no": ("integer", True, None),
        "state": ("character varying(10)", False, None),
        "origin": ("character varying(16)", False, None),
        "content_hash": ("character varying(64)", False, "''::character varying"),
        "lint_violations": ("jsonb", False, "'[]'::jsonb"),
        "base_version_id": ("uuid", True, None),
        "draft_revision": ("integer", False, "0"),
        "created_by_actor": ("uuid", True, None),
        "published_by": ("uuid", True, None),
        "published_at": ("timestamp with time zone", True, None),
        "retired_by": ("uuid", True, None),
        "retired_at": ("timestamp with time zone", True, None),
        "retire_reason": ("text", True, None),
        "superseded_by_version_id": ("uuid", True, None),
    },
    "chapter_reads": {
        "person_id": ("uuid", False, None),
        "chapter_id": ("uuid", False, None),
    },
    "subtopic_reads": {
        "person_id": ("uuid", False, None),
        "chapter_id": ("uuid", False, None),
        "subtopic_slug": ("character varying(64)", False, None),
    },
    "chapter_bookmarks": {
        "person_id": ("uuid", False, None),
        "course_id": ("uuid", False, None),
        "chapter_id": ("uuid", False, None),
    },
    "chapter_notes": {
        "person_id": ("uuid", False, None),
        "course_id": ("uuid", False, None),
        "chapter_id": ("uuid", False, None),
        "body": ("text", False, "''::text"),
    },
}


def _chapter(conn, tenant, course, number=1):
    chapter = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO mod_learning.chapters (id, tenant_id, "
            "course_id, number, title) VALUES (:id, :tenant, "
            ":course, :number, 'Chapter')"
        ),
        {"id": chapter, "tenant": tenant, "course": course, "number": number},
    )
    return chapter


def _bank(conn, tenant, course):
    bank = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO mod_learning.question_banks (id, "
            "tenant_id, course_id, kind) VALUES (:id, :tenant, "
            ":course, 'chapter')"
        ),
        {"id": bank, "tenant": tenant, "course": course},
    )
    return bank


def _question(conn, tenant, bank, ext="Q1"):
    question = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO mod_learning.questions (id, tenant_id, "
            "bank_id, ext_id, stem, type, rubric_category) VALUES "
            "(:id, :tenant, :bank, :ext, 'Why?', 'single', 'recall')"
        ),
        {"id": question, "tenant": tenant, "bank": bank, "ext": ext},
    )
    return question


def _observation_insert(table_name):
    relation = RELATIONS[table_name]
    values = {
        "id": bindparam("id"),
        "tenant_id": bindparam("tenant"),
        "person_id": bindparam("person"),
        "chapter_id": bindparam("chapter"),
    }
    if table_name in ("chapter_bookmarks", "chapter_notes"):
        values["course_id"] = bindparam("course")
    if table_name == "subtopic_reads":
        values["subtopic_slug"] = "heading"
    return relation.insert().values(**values)


def _statement_refused(conn, statement, params, state):
    with pytest.raises(DBAPIError) as caught, conn.begin_nested():
        conn.execute(statement, params)
    assert getattr(caught.value.orig, "sqlstate", None) == state


def test_curriculum_real_catalog_matches_immutable_source(learning_database):
    engine = create_engine(learning_database[0])
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            assert set(inspector.get_table_names(schema="mod_learning")) == set(
                ALL_TABLES
            )
            for table in (*TABLES, "question_bank_versions"):
                assert not inspector.has_table(table, schema="public")
                fks = _foreign_keys(conn, table)
                assert {fk[:4] for fk in fks} == FK_ORACLE[table] | {
                    (("tenant_id",), "public", "tenants", ("id",))
                }
                assert all(
                    fk[4] == FK_DELETE_RULE_ORACLE.get((table, fk[0]), "CASCADE")
                    for fk in fks
                )
                assert {
                    tuple(u["column_names"])
                    for u in inspector.get_unique_constraints(
                        table, schema="mod_learning"
                    )
                } == UNIQUE_ORACLE[table]
                assert {
                    (i["name"], tuple(i["column_names"]))
                    for i in inspector.get_indexes(table, schema="mod_learning")
                    if not i.get("duplicates_constraint")
                } == {
                    (f"ix_{table}_{c}", (c,)) for c in INDEX_ORACLE[table]
                } | INDEX_EXTRA_ORACLE.get(table, set())
                columns = conn.execute(
                    text(
                        "SELECT a.attname, pg_catalog.format_type(a.atttypid, "
                        "a.atttypmod), NOT a.attnotnull, "
                        "pg_catalog.pg_get_expr(d.adbin, "
                        "d.adrelid) FROM pg_catalog.pg_attribute a "
                        "LEFT JOIN pg_catalog.pg_attrdef d "
                        "ON d.adrelid=a.attrelid AND d.adnum=a.attnum WHERE "
                        "a.attrelid=CAST(:table AS regclass) AND a.attnum>0 AND "
                        "NOT a.attisdropped"
                    ),
                    {"table": f"mod_learning.{table}"},
                ).all()
                expected = COLUMN_ORACLE[table] | {
                    "id": ("uuid", False, None),
                    "tenant_id": ("uuid", False, None),
                    "created_at": ("timestamp with time zone", False, "now()"),
                    "updated_at": ("timestamp with time zone", False, "now()"),
                }
                assert {
                    name: (kind, nullable, default)
                    for name, kind, nullable, default in columns
                } == expected
                assert conn.execute(
                    text(
                        "SELECT relrowsecurity, relforcerowsecurity FROM "
                        "pg_catalog.pg_class WHERE oid=CAST(:table AS regclass)"
                    ),
                    {"table": f"mod_learning.{table}"},
                ).one() == (True, True)
                policies = {
                    row.policyname: row
                    for row in conn.execute(
                        text(
                            "SELECT policyname, permissive, roles, cmd, qual, "
                            "with_check FROM pg_catalog.pg_policies "
                            "WHERE schemaname='mod_learning' AND "
                            "tablename=:table"
                        ),
                        {"table": table},
                    )
                }
                extra = EXTRA_POLICY_ORACLE.get(table)
                assert set(policies) == {f"{table}_tenant_isolation"} | (
                    {extra} if extra else set()
                )
                if extra:
                    assert policies[extra].permissive == "RESTRICTIVE"
                policy = policies[f"{table}_tenant_isolation"]
                assert policy.roles == ["public"] and policy.cmd == "ALL"
                for expr in (policy.qual, policy.with_check):
                    assert "tenant_id" in expr and "app_current_tenant_id()" in expr
                for role in ("app_user", "platform_api"):
                    for privilege in (
                        "SELECT",
                        "INSERT",
                        "UPDATE",
                        "DELETE",
                        "TRUNCATE",
                        "REFERENCES",
                        "TRIGGER",
                    ):
                        expected_grant = privilege in ("SELECT", "INSERT") or (
                            table != "subtopic_reads"
                            and privilege in ("UPDATE", "DELETE")
                        )
                        assert (
                            conn.scalar(
                                text(
                                    "SELECT pg_catalog.has_table_privilege"
                                    "(:role, :table, :privilege)"
                                ),
                                {
                                    "role": role,
                                    "table": f"mod_learning.{table}",
                                    "privilege": privilege,
                                },
                            )
                            == expected_grant
                        )
    finally:
        engine.dispose()


def test_curriculum_two_tenant_rows_and_source_reference_semantics(learning_database):
    admin, app = (
        create_engine(learning_database[0]),
        create_engine(learning_database[1]),
    )
    a, b, plain_person = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        with admin.begin() as conn:
            _tenant(conn, a)
            _tenant(conn, b)
        with app.begin() as conn:
            _scope(conn, a)
            course = _course(conn, a)
            chapter = _chapter(conn, a, course)
            bank = _bank(
                conn, a, uuid.uuid4()
            )  # Source course reference is logical only.
            _question(conn, a, bank)
            for table in TABLES[3:]:
                conn.execute(
                    _observation_insert(table),
                    {
                        "id": uuid.uuid4(),
                        "tenant": a,
                        "person": plain_person,
                        "chapter": chapter,
                        "course": course,
                    },
                )
            for table in TABLES:
                assert (
                    conn.scalar(select(func.count()).select_from(RELATIONS[table])) == 1
                )
            for table in TABLES[3:]:
                _statement_refused(
                    conn,
                    _observation_insert(table),
                    {
                        "id": uuid.uuid4(),
                        "tenant": a,
                        "person": plain_person,
                        "chapter": chapter,
                        "course": course,
                    },
                    "23505",
                )
        with app.begin() as conn:
            _scope(conn, b)
            for table in TABLES:
                assert (
                    conn.scalar(select(func.count()).select_from(RELATIONS[table])) == 0
                )
            _refused(
                conn,
                (
                    "INSERT INTO mod_learning.chapters (id, tenant_id, "
                    "course_id, number, title) VALUES (:id, :tenant, "
                    ":course, 2, 'Cross')"
                ),
                {"id": uuid.uuid4(), "tenant": b, "course": course},
                "23503",
            )
            _refused(
                conn,
                (
                    "INSERT INTO mod_learning.questions (id, tenant_id, "
                    "bank_id, ext_id, stem, type, rubric_category) VALUES "
                    "(:id, :tenant, :bank, 'X', 'x', 'single', 'recall')"
                ),
                {"id": uuid.uuid4(), "tenant": b, "bank": bank},
                "23503",
            )
            # lr_0018's follow policy refuses a chapter this company doesn't see,
            # before the key (lr_0019) is asked.
            for table in TABLES[3:]:
                params = {
                    "id": uuid.uuid4(),
                    "tenant": b,
                    "person": plain_person,
                    "chapter": chapter,
                    "course": course,
                }
                _statement_refused(conn, _observation_insert(table), params, "42501")
                _statement_refused(
                    conn,
                    _observation_insert(table),
                    params | {"id": uuid.uuid4(), "chapter": uuid.uuid4()},
                    "42501",
                )
                _statement_refused(
                    conn,
                    _observation_insert(table),
                    params | {"id": uuid.uuid4(), "tenant": a},
                    "42501",
                )
            for table in TABLES:
                if table != "subtopic_reads":
                    assert (
                        conn.execute(
                            RELATIONS[table]
                            .delete()
                            .where(RELATIONS[table].c.tenant_id == bindparam("tenant"))
                            .returning(RELATIONS[table].c.id),
                            {"tenant": a},
                        ).all()
                        == []
                    )
        with app.begin() as conn:
            for table in TABLES:
                assert (
                    conn.scalar(select(func.count()).select_from(RELATIONS[table])) == 0
                )
            _refused(
                conn,
                (
                    "INSERT INTO mod_learning.question_banks (id, "
                    "tenant_id, course_id, kind) VALUES (:id, :tenant, "
                    ":course, 'chapter')"
                ),
                {"id": uuid.uuid4(), "tenant": a, "course": uuid.uuid4()},
                "42501",
            )
    finally:
        app.dispose()
        admin.dispose()


def test_defaults_json_shape_uniqueness_cascades_and_subtopic_grants(learning_database):
    admin, app = (
        create_engine(learning_database[0]),
        create_engine(learning_database[1]),
    )
    tenant, person = uuid.uuid4(), uuid.uuid4()
    try:
        with admin.begin() as conn:
            _tenant(conn, tenant)
        with app.begin() as conn:
            _scope(conn, tenant)
            course = _course(conn, tenant)
            chapter = _chapter(conn, tenant, course)
            bank = _bank(conn, tenant, course)
            question = _question(conn, tenant, bank)
            assert conn.execute(
                text(
                    "SELECT part, body_html, body_md, source_hash, "
                    "order_index FROM mod_learning.chapters"
                )
            ).one() == ("", "", "", "", 0)
            assert conn.execute(
                text("SELECT chapter_number, version FROM mod_learning.question_banks")
            ).one() == (None, 1)
            assert conn.execute(
                text(
                    "SELECT options, correct, category, explanation, weight "
                    "FROM mod_learning.questions"
                )
            ).one() == ([], [], None, "", 1)
            # Preserve heterogeneous historical JSONB lists, without DB shape CHECKs.
            conn.execute(
                text(
                    "UPDATE mod_learning.questions SET "
                    'options=\'[{"id":"A","text":"yes"},"legacy"]\'::jsonb, '
                    "correct='[\"A\",1]'::jsonb WHERE id=:id"
                ),
                {"id": question},
            )
            assert conn.execute(
                text("SELECT options, correct FROM mod_learning.questions")
            ).one() == ([{"id": "A", "text": "yes"}, "legacy"], ["A", 1])
            _refused(
                conn,
                (
                    "INSERT INTO mod_learning.chapters (id, tenant_id, "
                    "course_id, number, title) VALUES (:id, :tenant, "
                    ":course, 1, 'Duplicate')"
                ),
                {"id": uuid.uuid4(), "tenant": tenant, "course": course},
                "23505",
            )
            version = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO mod_learning.question_bank_versions "
                    "(id, tenant_id, bank_id, version_no, state, origin) "
                    "VALUES (:id, :tenant, :bank, 1, 'published', 'ui')"
                ),
                {"id": version, "tenant": tenant, "bank": bank},
            )
            conn.execute(
                text(
                    "UPDATE mod_learning.questions SET bank_version_id = :v "
                    "WHERE id = :id"
                ),
                {"v": version, "id": question},
            )
            _refused(
                conn,
                (
                    "INSERT INTO mod_learning.questions (id, tenant_id, "
                    "bank_id, bank_version_id, ext_id, stem, type, "
                    "rubric_category) VALUES "
                    "(:id, :tenant, :bank, :version, 'Q1', 'x', 'single', "
                    "'recall')"
                ),
                {
                    "id": uuid.uuid4(),
                    "tenant": tenant,
                    "bank": bank,
                    "version": version,
                },
                "23505",
            )
            # Restore the pre-version seed shape for the cascade checks
            # below (bank deletion cascades its questions).
            conn.execute(
                text(
                    "UPDATE mod_learning.questions SET bank_version_id = NULL "
                    "WHERE id = :id"
                ),
                {"id": question},
            )
            conn.execute(
                text("DELETE FROM mod_learning.question_bank_versions WHERE id = :id"),
                {"id": version},
            )
            for table in TABLES[3:]:
                conn.execute(
                    _observation_insert(table),
                    {
                        "id": uuid.uuid4(),
                        "tenant": tenant,
                        "person": person,
                        "chapter": chapter,
                        "course": course,
                    },
                )
            assert (
                conn.scalar(text("SELECT body FROM mod_learning.chapter_notes")) == ""
            )
            for sql in (
                "UPDATE mod_learning.subtopic_reads SET subtopic_slug='changed'",
                "DELETE FROM mod_learning.subtopic_reads",
            ):
                _refused(conn, sql, {}, "42501")
            for table in ("chapter_reads", "chapter_bookmarks", "chapter_notes"):
                conn.execute(
                    RELATIONS[table].update().values(person_id=bindparam("person")),
                    {"person": uuid.uuid4()},
                )
            conn.execute(
                text("DELETE FROM mod_learning.chapters WHERE id=:id"), {"id": chapter}
            )
            for table in TABLES[3:]:
                assert (
                    conn.scalar(select(func.count()).select_from(RELATIONS[table])) == 0
                )
            # Banks have no course FK, and are not cascaded by course deletion.
            conn.execute(
                text("DELETE FROM mod_learning.courses WHERE id=:id"), {"id": course}
            )
            assert (
                conn.scalar(text("SELECT count(*) FROM mod_learning.question_banks"))
                == 1
            )
            conn.execute(
                text("DELETE FROM mod_learning.question_banks WHERE id=:id"),
                {"id": bank},
            )
            assert conn.scalar(text("SELECT count(*) FROM mod_learning.questions")) == 0
    finally:
        app.dispose()
        admin.dispose()


def test_curriculum_missing_provider_is_refused_before_ddl(learning_database):
    from dotmac_kernel.migrations.verify import PrerequisiteNotSatisfiedError

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    revision = importlib.import_module(
        "dotmac_learning.migrations.versions.lr_0002_curriculum_reading"
    )
    engine = create_engine(learning_database[0])
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                conn.execute(
                    text("DROP FUNCTION public.app_current_tenant_id() CASCADE")
                )
                with Operations.context(MigrationContext.configure(conn)):
                    with pytest.raises(PrerequisiteNotSatisfiedError):
                        revision.upgrade()
                assert set(inspect(conn).get_table_names(schema="mod_learning")) == set(
                    ALL_TABLES
                )
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_curriculum_downgrade_preserves_first_slice_and_kernel(learning_database):
    from alembic import command
    from alembic.config import Config
    from tests.test_learning_catalog import (
        KERNEL_VERSIONS,
        LEARNING_VERSIONS,
        REPO_ROOT,
    )

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option("version_locations", f"{KERNEL_VERSIONS} {LEARNING_VERSIONS}")
    command.downgrade(cfg, "lr_0001_learning")
    engine = create_engine(learning_database[0])
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            assert set(inspector.get_table_names(schema="mod_learning")) == set(
                FIRST_TABLES
            )
            assert inspector.has_table("tenants", schema="public")
            assert inspector.has_table("parties", schema="public")
            assert inspector.has_table("party_persons", schema="public")
    finally:
        engine.dispose()


def _keys_of(conn):
    return {
        (table, key[:4])
        for table in TABLES[3:]
        for key in _foreign_keys(conn, table)
        if key[2] != "tenants"
    }


def _another_companys_row(conn, table, tenant, person, chapter, course) -> None:
    """Past the row policies, so only the key is asked. Rolled back by the
    caller."""
    for name in ("chapters", "courses", table):
        conn.execute(
            text(f"ALTER TABLE mod_learning.{name} NO FORCE ROW LEVEL SECURITY")
        )
    conn.execute(
        _observation_insert(table),
        {
            "id": uuid.uuid4(),
            "tenant": tenant,
            "person": person,
            "chapter": chapter,
            "course": course,
        },
    )


def test_a_mark_names_its_own_companys_lesson(learning_database):
    from alembic import command
    from alembic.config import Config
    from tests.test_learning_catalog import (
        KERNEL_VERSIONS,
        LEARNING_VERSIONS,
        REPO_ROOT,
    )

    admin, app = (
        create_engine(learning_database[0]),
        create_engine(learning_database[1]),
    )
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option("version_locations", f"{KERNEL_VERSIONS} {LEARNING_VERSIONS}")
    a, b, person = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        with admin.begin() as conn:
            _tenant(conn, a)
            _tenant(conn, b)
        with app.begin() as conn:
            _scope(conn, a)
            course = _course(conn, a)
            chapter = _chapter(conn, a, course)
        for table in TABLES[3:]:
            with admin.connect() as conn:
                transaction = conn.begin()
                try:
                    with pytest.raises(DBAPIError) as refused:
                        _another_companys_row(conn, table, b, person, chapter, course)
                    assert refused.value.orig.sqlstate == "23503"
                    assert f"fk_{table}_tenant_" in str(refused.value.orig)
                finally:
                    transaction.rollback()

        # down: the old keys are back, and one takes the row that doesn't fit
        command.downgrade(cfg, "lr_0018_lesson_bin")
        with admin.begin() as conn:
            old = _keys_of(conn)
            first = (("chapter_id",), "mod_learning", "chapters", ("id",))
            assert ("chapter_reads", first) in old
            _another_companys_row(conn, "chapter_reads", b, person, chapter, course)
            for name in ("chapters", "courses", "chapter_reads"):
                conn.execute(
                    text(f"ALTER TABLE mod_learning.{name} FORCE ROW LEVEL SECURITY")
                )

        # up again: refused in words, and nothing changed
        with pytest.raises(DBAPIError, match="not of its own company"):
            command.upgrade(cfg, "learning@head")
        with admin.connect() as conn:
            assert _keys_of(conn) == old
    finally:
        app.dispose()
        admin.dispose()
