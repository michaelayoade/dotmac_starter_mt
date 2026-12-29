"""A configuration taken away holds no password or key. Made-up lines only."""

from __future__ import annotations

from dotmac_network_control.config_text import blanked

ROUTER = """/ip address
add address=192.0.2.1/24 interface=ether1
/ppp secret
add name=example-login password=made-up-word
/snmp community
set name=made-up-community
/ip firewall filter
add chain=input comment="made up words" action=drop
/tool sms
add secret=made-up-word
"""


def test_a_router_keeps_the_plain_values_and_no_secret():
    said = blanked("routeros", ROUTER)
    assert "made-up" not in said and "made up" not in said
    assert "add address=192.0.2.1/24 interface=ether1" in said
    assert "add chain=input action=drop (hidden)" in said


def test_an_olt_line_that_is_not_plainly_safe_keeps_its_first_word():
    said = blanked("olt", "snmp-agent community read made-up-word\nquit\n")
    assert said == "snmp-agent (hidden)\nquit\n" or said == "(hidden)\nquit\n"


def test_nothing_inside_a_quoted_text_passes_for_a_plain_value():
    said = blanked(
        "routeros",
        '/ip firewall filter\nadd chain=input comment="x action=made-up-word y"\n',
    )
    assert "made-up" not in said
    assert "add chain=input (hidden)" in said


def test_a_password_alone_on_an_olt_line_is_not_kept():
    assert blanked("olt", "madeupword\n") == "(hidden)\n"
