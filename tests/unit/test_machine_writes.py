"""A write by machine names the version it read, on every road.

Read from the published description of the app, so nothing mounted is missed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from app.example.main import app

_SEEN = {"if-match", "seen", "expected_version"}

#: A removal with nothing to overwrite, and why it names no version.
_NAMED_REMOVALS = {
    "/auth/sessions": "ends the caller's sessions",
    "/auth/sessions/{session_id}": "ends a session: it holds nothing to lose",
    "/auth/push": "forgets this device's push address",
    "/access-admin/grants/{party_id}/{role_id}": "takes a named grant away",
}

_SAID: dict[str, Any] = app.openapi()


def _mounted(*methods: str) -> list[tuple[str, str]]:
    return [
        (method, path)
        for path, held in _SAID["paths"].items()
        for method in methods
        if method in held
    ]


def _named(method: str, path: str) -> set[str]:
    """The names a request gives, in headers, query and body."""
    operation = _SAID["paths"][path][method]
    names = {p["name"].lower() for p in operation.get("parameters", ())}
    schemas = _SAID["components"]["schemas"]
    for content in operation.get("requestBody", {}).get("content", {}).values():
        ref = content.get("schema", {}).get("$ref", "")
        names |= set(schemas.get(ref.rsplit("/", 1)[-1], {}).get("properties", ()))
    return names


#: Every published address that overwrites a record that is already there, and
#: every one that removes something that could have changed.
_OVERWRITES = [(m, p) for m, p in _mounted("put", "patch") if "{" in p]
_REMOVALS = [(m, p) for m, p in _mounted("delete") if p not in _NAMED_REMOVALS]


def test_there_are_writes_to_check() -> None:
    assert _OVERWRITES and _REMOVALS
    assert set(_NAMED_REMOVALS) <= set(_SAID["paths"])


@pytest.mark.parametrize(("method", "path"), _OVERWRITES + _REMOVALS)
def test_a_write_names_what_it_read(method: str, path: str) -> None:
    assert _named(method, path) & _SEEN, f"{method} {path}"


_PACKAGES = Path(__file__).resolve().parents[2] / "packages"

#: Hand-made web forms that overwrite what they drew: the template, the address
#: the form posts to and the field that says what it drew. These pages are not
#: in the published description, so they are named here.
_PAGES = (
    ("integration", "connections/detail.html", "save", "version"),
    ("integration", "connections/detail.html", "save_flow", "__version"),
    ("integration", "connections/detail.html", "save_sends", "seen"),
    ("integration", "connections/detail.html", "save_templates", "seen"),
    ("integration", "connections/detail.html", "save_answers", "seen"),
    ("integration", "connections/offered.html", "save_offered", "seen"),
    ("records", "records/field_kind.html", "field_save", "seen"),
    ("records", "records/field_list.html", "value_save", "seen"),
    ("records", "records/settings.html", "save_limit", "seen"),
    ("records", "records/settings.html", "save_setting", "seen"),
    ("reporting", "reporting/layout_edit.html", "layout_save", "seen"),
    ("workflow_runtime", "automations/form.html", "save", "version"),
    ("workflow_runtime", "automations/form.html", "publish", "version"),
    ("settings_admin", "settings_admin/page.html", "form_action", "version"),
    ("settings_admin", "settings_admin/words.html", "form_action", "version"),
)


@pytest.mark.parametrize(("module", "template", "address", "field"), _PAGES)
def test_a_hand_made_form_names_what_it_drew(
    module: str, template: str, address: str, field: str
) -> None:
    source = (
        _PACKAGES / f"dotmac-{module.replace('_', '-')}" / "src" / f"dotmac_{module}"
    )
    said = (source / "templates" / "admin" / template).read_text()
    # some templates get their address whole, not by its name
    whole = {"layout_save": "{{ save_url }}", "form_action": "{{ form_action }}"}
    action = whole.get(address, f"surface_url('{address}'")
    forms = [f for f in re.findall(r"<form.*?</form>", said, re.S) if action in f]
    # the last form of a list page makes a new one and overwrites nothing
    assert forms and re.search(rf'name="[^"]*{field}"', forms[0]), address
