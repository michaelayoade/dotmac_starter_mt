"""Every non-vendor module on one database: its tables keep companies apart.

A file of its own beside `test_self_composed_reference_app`, so that a journey
need not wait for it and each of the two is run whole.

KNOWN_CATALOG_VIOLATIONS holds open blockers, not permissions. It is compared
for equality: a new finding fails, and so does a fixed one until its line is
removed. Requires real Postgres, as the file beside it.
"""

from __future__ import annotations

from tests.reference_app.database import composed  # noqa: F401

#: Live-catalog contract (`dotmac_kernel.migrations.catalog`) on the migrated
#: database, keyed by the object each violation starts with.
KNOWN_CATALOG_VIOLATIONS = frozenset(
    {
        # bi_0023: trigger-fed queue table with no DML grant to platform_api.
        "mod_billing.platform_opening_check_queue",
        # learning, deliberate Academy parity; six keys.
        "mod_learning.chapter_reads.chapter_reads_chapter_id_fkey",
        "mod_learning.subtopic_reads.subtopic_reads_chapter_id_fkey",
        "mod_learning.chapter_bookmarks.chapter_bookmarks_course_id_fkey",
        "mod_learning.chapter_bookmarks.chapter_bookmarks_chapter_id_fkey",
        "mod_learning.chapter_notes.chapter_notes_course_id_fkey",
        "mod_learning.chapter_notes.chapter_notes_chapter_id_fkey",
    }
)


def test_tenant_tables_are_isolated(composed) -> None:  # noqa: F811
    _, _, report = composed
    assert report["expected_schemas"] and report["missing_schemas"] == []
    assert report["public_violations"] == []
    found = [v.split(" ", 1)[0].rstrip(":") for v in report["module_violations"]]
    assert sorted(found) == sorted(KNOWN_CATALOG_VIOLATIONS), "\n".join(
        report["module_violations"]
    )
