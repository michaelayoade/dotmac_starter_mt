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
  `status`, `state`, `outcome`, `last_outcome`, `*_status`, `*_state`.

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
    roots = sorted(ROOT.glob("packages/*/src/*/templates"))
    for extra in (ROOT / "templates", ROOT / "app"):
        if extra.is_dir():
            roots.extend(sorted(p for p in extra.rglob("templates") if p.is_dir()))
            if extra.name == "templates":
                roots.append(extra)
    return roots


def _terminal(node: nodes.Node) -> str | None:
    while isinstance(node, nodes.Filter):
        node = node.node
    if isinstance(node, nodes.Getattr):
        return node.attr
    if isinstance(node, nodes.Name):
        return node.name
    return None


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
    for output in tree.find_all(nodes.Output):
        for child in output.nodes:
            if isinstance(child, nodes.TemplateData):
                continue
            terminal = _terminal(child)
            if terminal is not None and _STATUS_NAME.fullmatch(terminal):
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


def test_the_shared_adopter_is_clean() -> None:
    rows = derived_rows()
    adopter = "packages/dotmac-durable-timers/"
    assert not [key for key in rows if key.startswith(adopter)]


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
