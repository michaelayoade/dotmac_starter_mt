"""The one same-site check refuses every way an address can leave the site."""

from __future__ import annotations

import pytest
from dotmac_kernel.web_deps import safe_next_url

LEAVING = [
    "/\t/evil.test",
    "/\n/evil.test",
    "/\r/evil.test",
    "/%09/evil.test",
    "/%0a/evil.test",
    "/%0D/evil.test",
    "/%5Cevil.test",
    "/%5cevil.test",
    "/%2F%2Fevil.test",
    "/%2f/evil.test",
    "/%252F%252Fevil.test",
    "/%25%35%43evil.test",
    "/%2509/evil.test",
    "/\\evil.test",
    "/\\\\evil.test",
    "//evil.test",
    "///evil.test",
    "/x?u=http://evil.test",
    "/x?q=a b",
    "/x?q=a\tb",
    "/x?q=a\\b",
    "/x#frag ment",
    "/a%3Fb//c://d",
    "/ /evil.test",
    "/\u2028/evil.test",
    "/\u200b/evil.test",
    "https://evil.test",
    "evil.test",
]


@pytest.mark.parametrize("raw", LEAVING)
def test_an_address_that_can_leave_the_site_is_refused(raw: str) -> None:
    assert safe_next_url(raw, default="/home") == "/home"
    assert safe_next_url(raw, default="") == ""


@pytest.mark.parametrize(
    "raw",
    [
        "/admin/customers/abc",
        "/admin/tickets?customer=1&sort=created_at",
        "/admin/customers?back=search%3DAda%26page%3D2",
        "/customers?search=john%20smith",
        "/customers?search=john+smith&status=ACTIVE",
        "/customers?search=a%26b%3Dc",
        "/customers?next=http%3A%2F%2Fexample.test%2Fx",
        "/customers?search=Ren%C3%A9e&city=Z%C3%BCrich",
        "/customers?q=%09tab%0Anewline%5Cslash",
        "/customers?search=Ren\u00e9e",
        "/customers?" + "&".join(f"f{i}=value%20{i}" for i in range(60)),
        "/customers?a=1#section-2",
    ],
)
def test_a_path_on_this_site_is_kept_as_written(raw: str) -> None:
    assert safe_next_url(raw, default="") == raw


def test_a_value_that_is_not_text_or_is_empty_gives_the_default() -> None:
    assert safe_next_url(None, default="/d") == "/d"
    assert safe_next_url(5, default="/d") == "/d"  # type: ignore[arg-type]
    assert safe_next_url("", default="/d") == "/d"
