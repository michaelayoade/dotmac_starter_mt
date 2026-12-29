"""A migration step names its own module's schema, or one it openly refers to.

A step that names a schema nobody creates stops every database at that step, and
no later step can repair it. Another module's schema is allowed when a step of
this module that names it also says so: it depends on that module's step, asks
whether it is there, or looks in the catalog. A table named without its schema
is a fault too: it is found only while ``public`` comes first. The reading is in
``scripts/migration_steps.py``, which the admission check uses too.
"""

from __future__ import annotations

from pathlib import Path

from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER

from scripts.migration_steps import schema_faults, steps

ROOT = Path(__file__).resolve().parents[2]


def test_no_step_names_a_schema_its_module_does_not_refer_to() -> None:
    lineages = steps(ROOT)
    owners = [(o.db_schema, o.branch_label) for o in MIGRATION_OWNER_LEDGER]
    faults = [
        f"{fault.file} {fault.text}" for fault in schema_faults(ROOT, owners, lineages)
    ]
    looked = sum(
        len(found)
        for folder, found in lineages.items()
        if folder.parent.name == "migrations"
    )
    assert looked > 500, "the steps were not found"
    assert not faults, "\n".join(faults)
