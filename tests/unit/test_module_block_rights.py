"""A module's block on another kind has its own data object: nothing without its
right, and nothing at all when the module is not loaded."""

from __future__ import annotations

from dotmac_kernel.contributions import ContributionRegistry
from dotmac_kernel.datasets import SourceColumn
from dotmac_kernel.modules import ModuleManifest

from tests.unit import test_dataset_export as export

_restore = export._restore
_record = export._record
_installed_feeds = export._installed_feeds
_real_audit = export._real_audit


def _marks(reader):
    return export.data(
        reader,
        code="probe_hire.place_marks",
        label="Place marks",
        columns=(
            SourceColumn("id", example="1"),
            SourceColumn("mark", label="Mark", example="x"),
        ),
        permission="probe_hire.read",
        export_permission="probe_hire.export",
    )


def test_no_value_without_the_modules_own_right(db, tenant_row) -> None:
    reader = export.Reader(rows=[{"id": "1", "mark": "kept"}])
    # every right on the kind it adds to, none of the module's
    export.refused(
        db,
        tenant_row,
        "permission",
        export.road.ExportForbidden,
        dataset=_marks(reader),
        perms=frozenset({"place.read", "place.change"}),
    )
    assert reader.queries == []


def test_a_module_that_is_not_loaded_brings_no_data() -> None:
    data = _marks(export.Reader(rows=[]))
    registry = ContributionRegistry(
        [ModuleManifest(code="probe_hire", version="1", datasets=(data,))]
    )
    assert [d.code for d in registry.datasets()] == ["probe_hire.place_marks"]
    assert registry.datasets(frozenset({"probe_hire"})) == ()
