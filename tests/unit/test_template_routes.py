"""scripts/template_routes.py finds a link that leads nowhere (not run)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import template_routes as check  # noqa: E402

GET, POST = frozenset({"GET"}), frozenset({"POST"})
ROUTES = {
    check.Route("dotmac_shop", "detail", frozenset({"id"}), GET, "/admin/shop/{id}"),
    check.Route("dotmac_shop", "save", frozenset({"id"}), POST, "/admin/shop/{id}/s"),
    check.Route("dotmac_other", "theirs", frozenset(), GET, "/admin/other"),
}


def _found(tmp_path: Path, name: str, text: str) -> list[str]:
    file = tmp_path / "packages/dotmac-shop/src/dotmac_shop" / name
    file.parent.mkdir(parents=True)
    file.write_text(text, encoding="utf-8")
    judge = check.Judge(ROUTES)
    if name.endswith(".html"):
        check.template(judge, tmp_path, file, Environment(autoescape=True))
    else:
        check.module(judge, tmp_path, file)
    return sorted(judge.findings)


@pytest.mark.parametrize(
    "right",
    [
        "<a href=\"{{ surface_url('detail', id=row.id) }}\">x</a>",
        "<a href=\"{{ surface_url('detail', **key) }}\">x</a>",
        '<form method="post" action="{{ surface_url(\'save\', id=1) }}"></form>',
        '<a href="/admin/shop/{{ row.id }}?tab=2">x</a>',
        '<a href="{{ worked_out }}">x</a>',
    ],
)
def test_a_link_that_leads_to_a_page_is_not_said(tmp_path: Path, right: str) -> None:
    assert _found(tmp_path, "page.html", right) == []


@pytest.mark.parametrize(
    ("wrong", "said"),
    [
        ("{{ surface_url('gone', id=1) }}", "no page 'gone'"),
        ("{{ surface_url('theirs') }}", "no page 'theirs' in dotmac_shop"),
        ("{{ surface_url('detail') }}", "is given nothing, takes id"),
        ("{{ surface_url('detail', id=1, x=2) }}", "is given id, x, takes id"),
        ("<form action=\"{{ surface_url('save', id=1) }}\">", "doesn't take GET"),
        ('<a href="/admin/shops">x</a>', "no page has the address /admin/shops"),
        ('<a href="/admin/shop/{{ i }}/s">x</a>', "doesn't take GET"),
    ],
)
def test_a_link_that_leads_nowhere_is_said(
    tmp_path: Path, wrong: str, said: str
) -> None:
    found = _found(tmp_path, "page.html", wrong)
    assert len(found) == 1 and said in found[0]


def test_an_address_written_in_a_module_is_asked_too(tmp_path: Path) -> None:
    text = 'A = f"/admin/shop/{x}"\nB = "/admin/shop/"\nC = f"/admin/nowhere/{x}"\n'
    found = _found(tmp_path, "web.py", text)
    assert len(found) == 1 and "web.py:3" in found[0]
