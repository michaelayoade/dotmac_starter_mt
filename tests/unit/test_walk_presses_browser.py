"""What the walk reader takes for a press at a browser, and the calls past the
page that stay red.
"""

from __future__ import annotations

from scripts.walk_presses import Browsing, Client, Page, past_the_page, sent

_SIGN_IN = {"username", "password"}


def _signed_in() -> Browsing:
    browser = Browsing()
    assert sent(browser, Page(browser), "/admin/login", _SIGN_IN) == "sign-in"
    return browser


def test_a_form_of_the_page_a_signed_in_browser_got_is_a_press() -> None:
    browser = _signed_in()
    assert sent(browser, Page(browser), "/admin/thing", set()) == "press"


def test_without_a_sign_in_nothing_is_a_press() -> None:
    browser = Browsing()
    assert sent(browser, Page(browser), "/admin/thing", set()) == "not judged"
    sent(browser, Page(browser), "/admin/login", {"link", "password"})
    assert sent(browser, Page(browser), "/admin/thing", set()) == "not judged"
    assert sent(browser, Page(browser), "/link/act", set()) == "open"


def test_a_page_this_browser_did_not_get_is_not_judged() -> None:
    browser = _signed_in()
    assert sent(browser, Page(Browsing()), "/admin/thing", set()) == "not judged"
    assert sent(browser, object(), "/admin/thing", set()) == "not judged"


def test_the_client_posts_past_the_page() -> None:
    assert past_the_page(Client(), "post")
    assert not past_the_page(Client(), "get")
