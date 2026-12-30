"""The definitions of reporting's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    day,
    existing,
    kept,
    kind,
    removed_only,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_reporting.models import (
    ExportRecord,
    FileLayout,
    PeriodClose,
    ReadyReportChoice,
    SavedView,
)

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "reporting.period_close.read", "See period close records.", ("admin",)
    ),
    PermissionSpec(
        "reporting.saved_view.read", "See saved report records.", ("admin",)
    ),
    PermissionSpec(
        "reporting.saved_view.change", "Change saved report records.", ("admin",)
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ExportRecord)
existing(
    ExportRecord,
    kind(
        "export_request",
        "Export",
        read="reporting.exports.administer",
        change="reporting.exports.administer",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="dataset_code",
        ends=kept("Who asked for which export."),
        made_by=(
            "dotmac_reporting.exports:request_export",
            "dotmac_reporting.exports:keep_figures",
        ),
    ),
    dataset_code=text("Dataset code", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(FileLayout)
existing(
    FileLayout,
    kind(
        "file_layout",
        "File layout",
        read="reporting.layouts.manage",
        change="reporting.layouts.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="retired_on",
        made_by=("dotmac_reporting.layouts:save_draft",),
    ),
    name=text("Name", 120),
    retired_on=day("Retired on"),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(PeriodClose)
existing(
    PeriodClose,
    kind(
        "period_close",
        "Period close",
        read="reporting.period_close.read",
        change="reporting.periods.close",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        ends=kept("The figures of a closed period."),
        made_by=("dotmac_reporting.figures:close_period",),
    ),
    title=text("Title", 200),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ReadyReportChoice)
existing(
    ReadyReportChoice,
    kind(
        "ready_report_choice",
        "Ready-made report choice",
        read="reporting.settings.read",
        change="reporting.settings.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        ends=removed_only("when it is put back to what the module declares"),
        made_by=("dotmac_reporting.figures:_new_choice",),
    ),
    code=text("Code", 120),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(SavedView)
existing(
    SavedView,
    kind(
        "saved_report",
        "Saved report",
        read="reporting.saved_view.read",
        change="reporting.saved_view.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=removed_only("when somebody who may change it deletes it"),
        made_by=("dotmac_reporting.figures:save_view",),
    ),
    name=text("Name", 120),
)
