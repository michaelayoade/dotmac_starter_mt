"""The app check refuses channels the inbox can't receive from, and an inbox
that can't keep its ticket link."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/app_check"))

from dotmac_app_check import baseline, checks, cli  # noqa: E402
from dotmac_app_check.source import App  # noqa: E402

RULES = cli.load_rules()
CONTRACT = "start-up:inbox-contract-missing:application"
LINK = "start-up:inbox-link-kind-missing:application"


def _found(tmp_path: Path, packages: tuple[str, ...], main: str) -> set[str]:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(main)
    (tmp_path / "poetry.lock").write_text(
        "".join(f'[[package]]\nname = "{p}"\nversion = "1.0"\n' for p in packages)
    )
    return {f.id for f in checks.inbox(App(tmp_path, RULES), RULES)}


UNBOUND = "start-up:inbox-channels-not-bound:application"
BINDS = (
    "from dotmac_inbox.integrator import with_channels\n"
    "modules = [with_channels(object())]\n"
)
DECLARES = (
    "from dotmac_inbox.integrator import receive_contract\nreceive_contract('x')\n"
)


def test_channels_without_the_contract_are_refused_and_never_recorded(
    tmp_path,
) -> None:
    found = _found(tmp_path, ("dotmac-inbox", "dotmac-ticketing"), BINDS)
    assert found == {CONTRACT, LINK}
    assert {CONTRACT, LINK, UNBOUND} <= baseline.ALWAYS


def test_a_declared_contract_with_no_channel_bound_is_refused(tmp_path) -> None:
    assert _found(tmp_path, ("dotmac-inbox",), DECLARES) == {UNBOUND}


def test_the_shared_pieces_satisfy_it(tmp_path) -> None:
    main = (
        BINDS
        + DECLARES
        + "from dotmac_ticketing.screens import standard\nstandard.install()\n"
        + "from dotmac_inbox import ticket_link\nticket_link.install()\n"
    )
    assert _found(tmp_path, ("dotmac-inbox", "dotmac-ticketing"), main) == set()


def test_an_inbox_with_no_outside_connections_is_asked_neither(tmp_path) -> None:
    assert _found(tmp_path, ("dotmac-inbox",), "x = 1\n") == set()


def test_an_app_without_an_inbox_is_left_alone(tmp_path) -> None:
    assert _found(tmp_path, ("dotmac-ticketing",), "x = 1\n") == set()
