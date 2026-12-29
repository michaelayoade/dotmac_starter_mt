"""`owner_repeats` takes the double-booking check out of the kernel's hands, so
the list of modules that use it is short and each one is named with its reason.

Not run yet."""

from __future__ import annotations

from pathlib import Path

from dotmac_billing.manifest import COMMANDS, module

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
# A new module here needs its own reason.
USERS = {"dotmac-billing": "its owner functions keep released repeat records and rules"}


def test_only_the_listed_modules_leave_repeats_to_their_owner() -> None:
    found = {
        path.relative_to(PACKAGES).parts[0]
        for path in PACKAGES.glob("*/src/**/*.py")
        if path.parts[-2] != "dotmac_kernel"
        and (
            "owner_repeats=True" in (text := path.read_text(encoding="utf-8"))
            or "repeat_rules=" in text
        )
    }
    assert found == set(USERS)


def test_every_billing_command_names_its_rule() -> None:
    assert sorted(command for command, _, _ in module.repeat_rules) == sorted(COMMANDS)
