"""The walks' browser sends only what a person at the page could send: one case
for each refusal (``tests/scenarios/browser_forms.py``), on made-up page text.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.scenarios.browser_forms import Chosen, Refused, pressed
from tests.scenarios.staff_road import posts_to

_PAGE = """
<form method="get" action="/thing"><input name="q"></form>
<form method="post" action="/thing">
  <input type="hidden" name="csrf_token" value="t1">
  <input type="hidden" name="action" value="save">
  <input type="hidden" name="link" id="link" value="">
  <input type="hidden" name="picked" value="">
  <input name="title" required maxlength="5">
  <input name="note" value="kept">
  <input name="locked" value="1" readonly>
  <input name="gone" value="1" disabled>
  <input type="checkbox" name="agree" value="yes">
  <input type="checkbox" name="told" checked>
  <select name="kind"><option value="a">A</option>
    <option value="b" selected>B</option><option value="c" disabled>C</option></select>
  <textarea name="why">
as typed</textarea>
  <input type="file" name="picture">
  <button>Save</button>
</form>
<form method="post" action="/thing">
  <input type="hidden" name="csrf_token" value="t2">
  <input type="hidden" name="action" value="stop">
  <button>Stop</button>
</form>
<form method="post" action="/day">
  <button name="do" value="in">Check in</button>
  <button name="do" value="out">Check out</button>
  <button name="do" value="away" disabled>Away</button>
</form>
<form method="post" action="/link">
  <input type="hidden" name="token" value="" data-link-token>
  <button disabled>Show</button>
</form>
<form method="post" action="/second">
  <input type="hidden" name="token" value="" data-link-token>
  <button name="do" value="show" disabled>Show</button>
  <button name="do" value="drop" disabled>Drop</button>
</form>
<form method="post" action="/unsigned">
  <input type="hidden" name="record" value="">
  <button disabled>Keep</button>
</form>
<form method="post" action="/place" data-ask-position>
  <input type="hidden" name="latitude"><input type="hidden" name="longitude">
  <button>Come</button>
</form>
<form method="post" action="/bare"><input name="note"></form>
<form method="post" action="/upload" enctype="multipart/form-data">
  <input type="file" name="paper" required>
  <button>Upload</button>
</form>
<form method="post" action="/two"><button>Yes</button></form>
<form method="post" action="/two"><button>No</button></form>
<form method="post" action="/off"><button disabled>Send</button></form>
<form method="post" action="/fixed">
  <input type="hidden" name="page" value="7">
  <button>Go</button>
</form>
"""


def _send(fields: dict[str, object], action: str = "/thing"):
    return pressed(_PAGE, "/page", action, fields)


def test_what_a_browser_sends_goes_along() -> None:
    target, data, _ = _send({"action": "save", "title": "new", "link": "x"})
    assert target == "/thing"
    assert data == {
        "csrf_token": "t1",
        "action": "save",
        "link": "x",
        "picked": "",
        "title": "new",
        "note": "kept",
        "locked": "1",
        "told": "on",
        "kind": "b",
        "why": "as typed",
        "picture": "",
    }


def test_a_form_drawn_with_its_full_address_is_this_pages() -> None:
    drawn = '<form method="post" action="https://app.example/thing"><button>Go</button>'
    at = "https://app.example/page"
    assert pressed(drawn + "</form>", at, "/thing", {})[0] == "/thing"
    with pytest.raises(Refused, match="no form on the page posts to"):
        pressed(drawn + "</form>", "https://other.example/page", "/thing", {})


def test_a_chosen_file_is_sent() -> None:
    _, _, files = _send({"paper": Chosen("a.csv", b"x")}, "/upload")
    assert files["paper"][:2] == ("a.csv", b"x")


def test_the_pressed_button_goes_along() -> None:
    assert _send({"do": "out"}, "/day")[1] == {"do": "out"}


def test_a_script_fills_the_box_and_switches_the_button_on() -> None:
    assert _send({"token": "abc"}, "/link")[1] == {"token": "abc"}


def test_a_position_is_filled_in_as_numbers() -> None:
    data = _send({"latitude": "6.5", "longitude": "3.3"}, "/place")[1]
    assert data == {"latitude": "6.5", "longitude": "3.3"}


def test_each_sign_is_one_a_script_of_the_product_looks_for() -> None:
    packages = Path(__file__).parents[2] / "packages"
    scripts = [p.read_text() for p in packages.glob("*/src/**/static/**/*.js")]
    # an opening page's script is a string beside its route
    scripts += [
        text
        for p in packages.glob("*/src/**/*.py")
        if "getElementById('opening')" in (text := p.read_text())
    ]
    for sign in (
        "[data-link-token]",
        'getElementById("link")',
        "getElementById('opening')",
        "form[data-ask-position]",
        "form[data-ask-place]",
        "[data-here]",
    ):
        assert any(sign in script for script in scripts), sign


def test_forms_told_apart_by_the_buttons_words() -> None:
    assert pressed(_PAGE, "/page", "/two", {}, "No")[0] == "/two"


@pytest.mark.parametrize(
    ("fields", "action", "words"),
    [
        ({"title": "x"}, "/nowhere", "no form on the page"),
        ({"title": "x"}, "/thing", "2 forms post to"),
        ({"action": "save", "title": "x", "other": "1"}, "/thing", "has no other"),
        ({"action": "save", "title": "x", "gone": "1"}, "/thing", "switched off"),
        ({"action": "save", "title": "x", "locked": "2"}, "/thing", "read-only"),
        ({"action": "save", "title": "x", "kind": "c"}, "/thing", "is not offered"),
        ({"action": "save", "title": "x", "agree": "no"}, "/thing", "is not offered"),
        ({"action": "save"}, "/thing", "needed and left empty"),
        ({"action": "save", "title": "longer"}, "/thing", "longer than the box"),
        (
            {"action": "save", "title": "x", "csrf_token": "mine"},
            "/thing",
            "can't be changed",
        ),
        ({"action": "save", "title": "x", "picture": "a"}, "/thing", "no file"),
        ({}, "/day", "say which button"),
        ({"do": "lunch"}, "/day", "no button says"),
        ({"do": "away"}, "/day", "no button says"),
        ({}, "/link", "switched off"),
        ({}, "/off", "switched off"),
        ({}, "/two", "2 forms post to"),
        ({"page": "8"}, "/fixed", "can't be changed"),
        ({"action": "save", "title": "x", "picked": "7"}, "/thing", "can't be"),
        ({"record": "7"}, "/unsigned", "switched off"),
        ({"token": "abc", "do": "drop"}, "/second", "no button says"),
        ({"latitude": "not", "longitude": "3.3"}, "/place", "can't be changed"),
        ({"note": "x"}, "/bare", "has no button"),
        ({}, "/upload", "no file is sent"),
        (
            {"action": "save", "title": Chosen("a.csv", b"x")},
            "/thing",
            "no file can be chosen",
        ),
    ],
)
def test_what_a_person_could_not_do_is_refused(
    fields: dict[str, object], action: str, words: str
) -> None:
    with pytest.raises(Refused, match=words):
        _send(fields, action)


def test_a_walk_posts_to_an_address_written_in_full() -> None:
    """A page with versions writes its forms' whole addresses, as `url_for` does."""
    drawn = httpx.Response(
        200,
        text='<form method="post" action="https://own.example/of/1/versions">'
        '<input name="name"><button>Save</button></form>',
        request=httpx.Request("GET", "https://own.example/brand"),
    )
    assert posts_to(drawn, "/of/1/versions") == "/of/1/versions"
    address, data, _ = pressed(
        drawn.text, str(drawn.url), "/of/1/versions", {"name": "Made-up"}
    )
    assert (address, data) == ("/of/1/versions", {"name": "Made-up"})
