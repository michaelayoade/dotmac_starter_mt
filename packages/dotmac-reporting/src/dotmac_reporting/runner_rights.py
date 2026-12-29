"""What reporting's own tables give a limited runner login: the export records,
and saved views only where their cleanup job is held."""

from __future__ import annotations

from collections.abc import Collection

from dotmac_kernel.runner_rights import (
    DELETE,
    SELECT,
    UPDATE,
    RightsPart,
    TableRight,
)


def reporting_part(*, jobs: Collection[tuple[str, str]]) -> RightsPart:
    """``jobs``: ``(module, code)`` of the jobs the runner holds."""
    tables = [
        TableRight(
            "mod_reporting.export_records",
            (SELECT, UPDATE),
            "make, fail and expire exports",
        ),
        TableRight(
            "mod_reporting.file_layouts", (SELECT,), "the layout a file is made with"
        ),
        TableRight(
            "mod_reporting.file_layout_versions",
            (SELECT,),
            "the version a request fixed",
        ),
    ]
    if ("reporting", "view_cleanup") in jobs:
        tables.append(
            TableRight(
                "mod_reporting.saved_views",
                (SELECT, DELETE),
                "the view cleanup job",
            )
        )
    return RightsPart(
        owner="reporting",
        framework=True,
        schemas=("mod_reporting",),
        tables=tuple(tables),
    )


__all__ = ["reporting_part"]
