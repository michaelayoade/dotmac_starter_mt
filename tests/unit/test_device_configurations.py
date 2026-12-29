"""What may be shown of a kept configuration, and where an export may go.

Written from the rule, not run: the secret words below are made up.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_integration.export_sink import sink, taking
from dotmac_network_control.config_text import (
    compared,
    fingerprint,
    lines_of,
    shown,
)

_OLD = """# 2026-01-01 10:00:00 by RouterOS
/ip address
add address=192.0.2.1/24 interface=ether1
/ppp secret
add name=somebody password=made-up-one
/snmp community
set [ find default=yes ] name=made-up-community
"""


def _seen(text: str) -> list[str | None]:
    return shown("routeros", lines_of(text))


def test_only_the_plainly_safe_line_is_shown() -> None:
    assert _seen(_OLD) == [
        "/ip address",
        "add address=192.0.2.1/24 interface=ether1",
        "/ppp secret",
        None,
        "/snmp community",
        None,
    ]


@pytest.mark.parametrize(
    "line",
    [
        'add address=192.0.2.1 comment="made up words"',
        "add address=192.0.2.1 new-key=1",
        'add name=ether1 interface="two words"',
    ],
)
def test_a_line_we_cannot_tell_about_is_secret(line: str) -> None:
    assert _seen(f"/ip address\n{line}\n")[1] is None


def test_an_unknown_part_is_secret() -> None:
    assert _seen("/tool made-up\nadd address=192.0.2.1\n") == [None, None]


def test_a_continued_line_is_judged_whole() -> None:
    text = "/ip address\nadd address=192.0.2.1 \\\n    password=made-up\n"
    assert _seen(text)[1] is None


def test_an_olt_line_with_an_unknown_word_is_secret() -> None:
    lines = ["interface gpon 0/1", "snmp-agent community read made-up", "password 12"]
    assert shown("olt", lines) == ["interface gpon 0/1", None, None]


def test_a_secret_line_says_only_whether_it_changed() -> None:
    newer = _OLD.replace("made-up-one", "made-up-two").replace(
        "2026-01-01", "2026-01-02"
    )
    found = compared("routeros", _OLD, newer)
    assert ("changed", "hidden, changed") in found
    assert ("same", "hidden, same") in found
    assert not any("made-up" in line for _, line in found)


def test_the_time_of_an_export_does_not_make_it_changed() -> None:
    assert fingerprint(_OLD) == fingerprint(_OLD.replace("2026-01-01", "2026-02-02"))


def test_an_export_nobody_asked_for_has_nowhere_to_go() -> None:
    with pytest.raises(LookupError):
        sink(installation_id=uuid4(), content=b"made up")


def test_an_export_over_the_limit_is_refused_and_not_held() -> None:
    with taking(4) as box:
        with pytest.raises(LookupError):
            sink(installation_id=uuid4(), content=b"made up")
        assert box.too_big and not box.taken
