"""A record only commands write."""

from __future__ import annotations

import pytest
from dotmac_kernel import command_guard, write_rules
from dotmac_kernel.doctype import EVERYONE_WITH_THE_RIGHT, KindError, Lifecycle, kind


def _made(**said):
    return kind(
        "moment",
        "Moment",
        read="made.moments.read",
        change="made.moments.change",
        lifecycle=Lifecycle(none_because="made for a test"),
        sees=EVERYONE_WITH_THE_RIGHT,
        **said,
    )


def test_it_has_no_import() -> None:
    assert _made(written_by="command").import_right == ""


def test_no_other_writer_can_be_said() -> None:
    with pytest.raises(KindError, match="written_by"):
        _made(written_by="job")


def test_outside_a_command_nothing_is_declared() -> None:
    assert not command_guard.command_declares(None, "moments")
    assert write_rules._by_command in write_rules.CHECKS
