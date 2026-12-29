"""Each action of an asset declares what it writes, so that the register's words
about who writes a table can be checked. Written, not run."""

from __future__ import annotations

import pytest
from dotmac_assets import actions, models

_EVENT = "AssetLifecycleEvent"


@pytest.mark.parametrize(
    ("declared", "code", "writes"),
    [
        ("ASSET_ACTIONS", "move", {"Asset", _EVENT}),
        ("ASSET_ACTIONS", "record_cost", {"Asset", "AssetBook"}),
        ("ASSET_ACTIONS", "take_back", {"Asset", "AssetAssignment", _EVENT}),
        ("ASSET_ACTIONS", "report_faulty", {"Asset", "AssetBook", _EVENT}),
        ("ASSET_ACTIONS", "send_to_repair", {"Asset", "AssetBook", _EVENT}),
        (
            "MAINTENANCE_ACTIONS",
            "finish",
            {"AssetMaintenance", "Asset", "AssetBook", _EVENT},
        ),
        (
            "MAINTENANCE_ACTIONS",
            "cancel",
            {"AssetMaintenance", "Asset", "AssetBook", _EVENT},
        ),
        ("DISPOSAL_ACTIONS", "cancel", {"AssetDisposal", _EVENT}),
        ("RUN_ACTIONS", "book", {"WriteOffRun", "AssetBook", _EVENT}),
        ("VALUATION_ACTIONS", "book", {"AssetValuation", "AssetBook", _EVENT}),
        ("RUN_ACTIONS", "reverse", {"WriteOffRun", "Asset", "AssetBook", _EVENT}),
        ("BOOKING_ACTIONS", "approve", {"VehicleBooking"}),
        ("BOOKING_ACTIONS", "bring_back", {"VehicleBooking", "Vehicle"}),
    ],
)
def test_an_action_declares_what_it_writes(declared, code, writes) -> None:
    command = next(c for key, c in getattr(actions, declared).items() if key == code)
    named = {m.__name__ for m in command.writes if hasattr(models, m.__name__)}

    assert writes <= named
    assert named - writes <= {"AssetAssignmentLine", "WriteOffLine"}
