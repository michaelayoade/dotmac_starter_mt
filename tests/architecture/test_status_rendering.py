"""A status is rendered through the shared `status_badge`, never as a stored word.

`SubscriberStatus.suspended` printed to a screen is the defect this holds in
place: a stored engineering code reaching a reader. The shared path is the
kernel's `status_of(vocabulary, value)` global feeding `dotmac-ui`'s
`status_badge(label, tone)`. This test finds templates that render a status any
other way.

It is a two-directional RATCHET (ADR-0018 / rule 25), not a clean assertion:
`status_render_baseline.json` freezes today's rows exactly. A new row fails, and
a retired row ALSO fails until the baseline is lowered, so the count cannot
drift silently. On a mismatch the failure message prints the full expected
JSON; a baseline is regenerated from that output, never edited by hand.

What it parses: every template under each `templates` root (the kernel and every
package under `packages/*/src/*`). Jinja is parsed to an AST, not grepped:

* (a) a call to any macro named `*badge*` that is not `status_badge` imported
  from `dotmac_ui/components/status_badge.html` (the kernel's table-macro
  look-alike, a module's local `ui.badge(...)`);
* (b) an output expression whose terminal name or attribute reads as a status:
  `status`, `state`, `outcome`, `last_outcome`, `*_status`, `*_state`, including
  through filters, conditionals, `or`/`and`, `~`, a trailing `.value`/`.name`,
  a string method call and a string subscript;
* (c) an argument to the shared `status_badge` that itself ends in a status
  name (`status_badge(job.last_outcome)` passes the stored word as the label).

NOT COUNTED, because no stored word reaches a reader: a value inside a
``class`` or ``data-*-state`` attribute (a style hook), and ``words.<name>``
(the template's own declared wording).

UNMONITORED REGIONS, stated rather than implied. This is a name heuristic.
Statuses under other names (`e.action`, `item.source`), statuses written as
literals (a hardcoded `(paused)`), statuses assembled in Python or inside
`{% set %}` before output, and templates held as strings in `.py` files are not
seen. A green run means "no known-shaped rendering outside the shared path", not
"every status is rendered through it".
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from jinja2 import Environment, TemplateSyntaxError, nodes

ROOT: Final[Path] = Path(__file__).resolve().parents[2]
BASELINE_PATH: Final[Path] = Path(__file__).parent / "status_render_baseline.json"

SHARED_TEMPLATE: Final[str] = "dotmac_ui/components/status_badge.html"
SHARED_MACRO: Final[str] = "status_badge"

_STATUS_NAME = re.compile(r"^(status|state|outcome|last_outcome|\w+_status|\w+_state)$")

# Parse only; nothing is rendered, so autoescape is irrelevant here.
_ENV = Environment(autoescape=True)


def template_roots() -> list[Path]:
    """Every templates root, derived by glob so a new package joins the scan."""
    roots = sorted(ROOT.glob("packages/*/src/*/**/templates"))
    for extra in (ROOT / "templates", ROOT / "app"):
        if extra.is_dir():
            roots.extend(sorted(p for p in extra.rglob("templates") if p.is_dir()))
            if extra.name == "templates":
                roots.append(extra)
    return roots


_STRING_METHODS: Final[frozenset[str]] = frozenset(
    {"upper", "lower", "title", "capitalize", "strip", "replace", "casefold"}
)


def _terminals(node: nodes.Node) -> list[str]:
    """Every name an output expression can end in.

    Looks inside filters, conditionals (`a if c else b`), `or`/`and`, `~`
    concatenation, a trailing `.value`/`.name` (an enum's stored word), a string
    method call and a string subscript, so a status
    reached through any of them is still a status.
    """
    if isinstance(node, nodes.Filter):
        return _terminals(node.node) if node.node is not None else []
    if isinstance(node, nodes.CondExpr):
        found = _terminals(node.expr1)
        if node.expr2 is not None:
            found += _terminals(node.expr2)
        return found
    if isinstance(node, nodes.Or | nodes.And):
        return _terminals(node.left) + _terminals(node.right)
    if isinstance(node, nodes.Concat):
        return [name for child in node.nodes for name in _terminals(child)]
    if isinstance(node, nodes.Call) and isinstance(node.node, nodes.Getattr):
        # A string method on a status (`job.status.upper()`) still prints it.
        if node.node.attr in _STRING_METHODS:
            return _terminals(node.node.node)
        return []
    if isinstance(node, nodes.Getitem):
        key = node.arg
        if isinstance(key, nodes.Const) and isinstance(key.value, str):
            return [key.value]
        return []
    if isinstance(node, nodes.Getattr):
        if node.attr in {"value", "name"}:
            return _terminals(node.node) or [node.attr]
        return [node.attr]
    if isinstance(node, nodes.Name):
        return [node.name]
    return []


#: Markup whose value names a look, never text a reader is shown.
_STYLE_HOOK: Final = re.compile(
    r"""\s(?:class|data-state|data(?:-[a-z]+)*-state)=(?:"[^"<>]*|'[^'<>]*)$"""
)


def _is_interface_word(node: nodes.Node) -> bool:
    """``words.state``: the template's own heading or label, already declared
    wording, not a record's stored status."""
    return (
        isinstance(node, nodes.Getattr | nodes.Getitem)
        and isinstance(node.node, nodes.Name)
        and node.node.name == "words"
    )


def _printed(output: nodes.Output) -> Iterator[nodes.Node]:
    """The expressions of one output that put text in front of a reader."""
    markup = ""
    for child in output.nodes:
        if isinstance(child, nodes.TemplateData):
            markup += child.data
        elif not _STYLE_HOOK.search(markup) and not _is_interface_word(child):
            yield child


def _callee(node: nodes.Call) -> str | None:
    target = node.node
    if isinstance(target, nodes.Name):
        return target.name
    if isinstance(target, nodes.Getattr):
        return target.attr
    return None


def scan_source(source: str) -> Counter[str]:
    """Rows found in one template source: `kind:name` -> count."""
    tree = _ENV.parse(source)
    shared_imported = False
    for node in tree.find_all(nodes.FromImport):
        if getattr(node.template, "value", None) != SHARED_TEMPLATE:
            continue
        for item in node.names:
            name, alias = item if isinstance(item, tuple) else (item, None)
            if name == SHARED_MACRO and alias is None:
                shared_imported = True
    rows: Counter[str] = Counter()
    for call in tree.find_all(nodes.Call):
        callee = _callee(call)
        if callee is None or "badge" not in callee.lower():
            continue
        is_shared = (
            callee == SHARED_MACRO
            and shared_imported
            and isinstance(call.node, nodes.Name)
        )
        if not is_shared:
            rows[f"badge-call:{callee}"] += 1
            continue
        arguments = [*call.args, *(kwarg.value for kwarg in call.kwargs)]
        for argument in arguments:
            for terminal in _terminals(argument):
                if _STATUS_NAME.fullmatch(terminal):
                    rows[f"badge-arg:{terminal}"] += 1
    for output in tree.find_all(nodes.Output):
        for child in _printed(output):
            for terminal in _terminals(child):
                if _STATUS_NAME.fullmatch(terminal):
                    rows[f"status-output:{terminal}"] += 1
    return rows


def derived_rows() -> dict[str, int]:
    rows: dict[str, int] = {}
    for root in template_roots():
        for path in sorted(root.rglob("*.html")):
            rel = path.relative_to(ROOT).as_posix()
            try:
                found = scan_source(path.read_text(encoding="utf-8"))
            except TemplateSyntaxError:
                rows[f"{rel}::unparsed"] = 1
                continue
            for key, count in found.items():
                rows[f"{rel}::{key}"] = count
    return dict(sorted(rows.items()))


def _expected_json(rows: dict[str, int]) -> str:
    return json.dumps({"rows": rows}, indent=2, sort_keys=True) + "\n"


def test_status_rendering_matches_the_frozen_baseline() -> None:
    rows = derived_rows()
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["rows"]
    assert rows == baseline, (
        "status rendering outside the shared `status_badge` changed. A NEW row is "
        "a status rendered as a stored word or through a look-alike badge: route "
        "it through `status_of(...)` + dotmac-ui `status_badge`. A REMOVED row "
        "means the baseline must be lowered. Expected "
        f"{BASELINE_PATH.name}:\n{_expected_json(rows)}"
    )


def test_the_scan_reaches_real_templates() -> None:
    """Non-vacuity: a scan over nothing would pass for the wrong reason."""
    roots = template_roots()
    assert len(roots) >= 5
    assert sum(1 for root in roots for _ in root.rglob("*.html")) > 50


def test_a_look_alike_badge_and_a_raw_status_would_fire() -> None:
    planted = (
        '{% from "components/table_macros.html" import status_badge %}'
        "{{ status_badge(x.status) }}{{ ui.badge(e.status) }}"
        "{{ job.last_outcome }}{{ item.billing_state | upper }}"
    )
    rows = scan_source(planted)
    assert rows["badge-call:status_badge"] == 1
    assert rows["badge-call:badge"] == 1
    assert rows["status-output:last_outcome"] == 1
    assert rows["status-output:billing_state"] == 1


def test_the_shared_badge_and_a_labelled_value_do_not_fire() -> None:
    clean = (
        f'{{% from "{SHARED_TEMPLATE}" import {SHARED_MACRO} %}}'
        '{% set o = status_of("x.y", job.last_outcome) %}'
        "{{ status_badge(o.label, o.tone) }}{{ o.label }}"
    )
    assert scan_source(clean) == Counter()


def test_importing_the_name_from_another_template_does_not_launder_it() -> None:
    planted = '{% from "layouts/other.html" import status_badge %}{{ status_badge(s) }}'
    assert scan_source(planted)["badge-call:status_badge"] == 1


def test_a_stored_status_passed_to_the_shared_badge_would_fire() -> None:
    planted = (
        f'{{% from "{SHARED_TEMPLATE}" import {SHARED_MACRO} %}}'
        "{{ status_badge(job.last_outcome) }}"
        "{{ status_badge(label=item.billing_state, tone=t) }}"
    )
    rows = scan_source(planted)
    assert rows["badge-arg:last_outcome"] == 1
    assert rows["badge-arg:billing_state"] == 1


def test_a_status_behind_a_conditional_or_concat_or_value_would_fire() -> None:
    assert scan_source("{{ a.status if x else b.state }}") == Counter(
        {"status-output:status": 1, "status-output:state": 1}
    )
    assert scan_source("{{ job.outcome or 'none' }}")["status-output:outcome"] == 1
    assert (
        scan_source("{{ 'x' ~ job.last_outcome }}")["status-output:last_outcome"] == 1
    )
    assert scan_source("{{ job.status.value }}")["status-output:status"] == 1
    assert (
        scan_source("{{ (job.status | upper) if x else '' }}")["status-output:status"]
        == 1
    )


def test_a_label_argument_and_an_unrelated_conditional_do_not_fire() -> None:
    clean = (
        f'{{% from "{SHARED_TEMPLATE}" import {SHARED_MACRO} %}}'
        "{{ status_badge(o.label, o.tone) }}{{ a.name if x else b.title }}"
    )
    assert scan_source(clean) == Counter()


def test_a_status_behind_a_method_call_subscript_or_name_would_fire() -> None:
    assert scan_source("{{ job.status.upper() }}")["status-output:status"] == 1
    assert scan_source("{{ job['last_outcome'] }}")["status-output:last_outcome"] == 1
    assert scan_source("{{ job.state.name }}")["status-output:state"] == 1
    assert scan_source("{{ job.title.upper() }}") == Counter()
    assert scan_source("{{ job['title'] }}") == Counter()


def test_a_style_hook_and_an_interface_word_are_not_a_printed_status() -> None:
    hooks = (
        '<li class="step step--{{ state }}" data-figure-state="{{ figure.state }}">'
        '<th data-label="{{ words.state }}">{{ words["state"] }}</th></li>'
    )
    assert scan_source(hooks) == Counter()
    printed = (
        '<li class="step">{{ job.state }}</li>'
        '<li title="{{ job.state }}"></li><li aria-label="{{ job.state }}"></li>'
        '<li data-label="{{ row.status }}"></li>'
        '<td class="x">{{ row.words.state }}</td>'
    )
    assert scan_source(printed) == Counter(
        {"status-output:state": 4, "status-output:status": 1}
    )
