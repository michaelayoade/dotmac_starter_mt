"""The name of a login made by itself, and which services get one."""

from __future__ import annotations

from uuid import uuid4

from dotmac_network_access import settings


def test_the_pattern_fills_in_numbers_and_drops_odd_signs(monkeypatch) -> None:
    monkeypatch.setattr(
        settings, "resolve_value", lambda *a, **k: "{customer} {service}!@net"
    )
    assert settings.login_name(None, uuid4(), "SVC-7", "C-1") == "C-1SVC-7@net"


def test_only_the_kinds_set_get_a_login(monkeypatch) -> None:
    said = {"login.draft": True, "login.service_kinds": "Internet, voice"}
    monkeypatch.setattr(settings, "resolve_value", lambda db, d, key, **k: said[key])
    assert settings.wanted(None, uuid4(), "internet")
    assert not settings.wanted(None, uuid4(), "hosting")
    said["login.draft"] = False
    assert not settings.wanted(None, uuid4(), "internet")
