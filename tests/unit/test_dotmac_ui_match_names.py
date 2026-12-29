"""``match_names``: two lists paired by a choice, drawn without script."""

from __future__ import annotations

from dotmac_ui.components import MATCH_NAMES, template_dir
from jinja2 import Environment, FileSystemLoader

WORDS = {"name": "Heading", "choice": "Field", "blank": "None"}
OPTIONS = [("a", "Account"), ("b", "Bank")]


def _draw(rows, **kw) -> str:
    env = Environment(loader=FileSystemLoader(template_dir()), autoescape=True)
    module = env.get_template(MATCH_NAMES.template).module
    return str(module.match_names("col", rows, OPTIONS, WORDS, **kw))


def test_fixed_names_are_shown_and_sent() -> None:
    page = _draw([{"name": "Acct <no>", "choice": "b"}])
    assert "Acct &lt;no&gt;" in page
    assert 'type="hidden" name="col-0-name"' in page
    assert 'name="col-0-choice"' in page and 'value="b" selected' in page


def test_typed_names_and_empty_pairs() -> None:
    page = _draw([], editable=True, blank_rows=2)
    assert 'name="col-1-name"' in page and 'name="col-1-choice"' in page
    assert "hidden" not in page
    assert page.count('class="dmui-match__pair"') == 2
