"""Ids cut short, and whether a person reads one as a number.

A record without a number of its own shows a name, a date or "Open". The front
or the end of its id, put where a number stands, is a number nobody gave out.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass

from dotmac_app_check.source import App

#: A name that holds a row's id, or another system's.
_AN_ID = re.compile(r"(?i)(^|_)(id|uuid|guid|pk)$")
#: What leaves a value the same value.
_SAME = frozenset({"upper", "lower", "replace", "strip", "str", "hex"})
#: The characters of an id written without its dashes.
_WHOLE = 32
_PARTS = frozenset({"split", "rsplit", "partition", "rpartition"})
#: Calls that only look a value up.
_LOOKS_UP = frozenset(
    {"in_", "like", "ilike", "startswith", "endswith", "contains", "filter_by"}
)
_LOGS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        return f"{owner}.{node.attr}" if owner else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _last(node: ast.AST) -> str:
    return _dotted(node).rsplit(".", 1)[-1]


def _text(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


#: A helper that reads a field by its name: `_value(row, "id")`.
_READS = re.compile(r"(?i)(^_*(get|read|value|attr|field)|(get|value|attr|field)$)")


def _named(node: ast.AST) -> str:
    """The name a value is read by: `r.id`, `r["id"]`, `r.get("id")`,
    `getattr(r, "id")`, `_value(r, "id")`."""
    if isinstance(node, ast.Subscript):
        return _text(node.slice) or ""
    if isinstance(node, ast.Call):
        args = node.args
        if _last(node) == "get" and isinstance(node.func, ast.Attribute) and args:
            if key := _text(args[0]):
                return key
        if len(args) > 1 and _READS.search(_last(node)):
            return _text(args[1]) or ""
        return ""
    return _last(node)


def peeled(node: ast.AST) -> ast.AST:
    while True:
        if isinstance(node, ast.Call) and _last(node) in _SAME:
            if isinstance(node.func, ast.Attribute):
                node = node.func.value
            elif node.args:
                node = node.args[0]
            else:
                return node
        elif isinstance(node, ast.Attribute) and node.attr == "hex":
            node = node.value
        else:
            return node


def _keeps_it_all(at: ast.Slice, value: ast.AST) -> bool:
    """A bound no shorter than an id is the room a column has, not a cut."""
    upper = at.upper
    if at.lower is not None or not isinstance(upper, ast.Constant):
        return False
    if not isinstance(upper.value, int) or upper.value < _WHOLE:
        return False
    # With its dashes an id has four characters more.
    return upper.value >= _WHOLE + 4 or any(
        isinstance(n, ast.Attribute)
        and n.attr == "hex"
        or isinstance(n, ast.Constant)
        and n.value == "-"
        for n in ast.walk(value)
    )


def _is_id(node: ast.AST, ids: frozenset[str] | set[str]) -> bool:
    if isinstance(node, ast.Name) and node.id in ids:
        return True
    return bool(_AN_ID.search(_named(node)))


def is_cut(
    node: ast.AST,
    held: set[str],
    drawn: set[str],
    ids: frozenset[str] | set[str] = frozenset(),
    helpers: frozenset[str] = frozenset(),
) -> bool:
    """Whether this is a piece of an id: `x.id.hex[:8]`, `[-6:]`, `split("-")[-1]`,
    or `short(x.id)` where `short` cuts what it is given."""
    node = peeled(node)
    if isinstance(node, ast.Name) and node.id in held:
        return True
    if isinstance(node, ast.Call) and _last(node) in helpers:
        return bool(node.args) and _is_id(peeled(node.args[0]), ids)
    if not isinstance(node, ast.Subscript):
        return False
    cut, at = node.value, node.slice
    parted = (
        isinstance(cut, ast.Call)
        and _last(cut) in _PARTS
        and isinstance(cut.func, ast.Attribute)
    )
    if isinstance(at, ast.Slice):
        if at.upper is None and at.lower is None or _keeps_it_all(at, cut):
            return False
    elif parted:
        cut = cut.func.value  # type: ignore[attr-defined]
    else:
        return False
    cut = peeled(cut)
    return _dotted(cut) not in drawn and _is_id(cut, ids)


def assigned(
    nodes: list[ast.AST],
    made: frozenset[str],
    helpers: frozenset[str] = frozenset(),
) -> tuple[set[str], set[str], set[str]]:
    """(names that hold a cut id, a value drawn here, a whole id)."""
    drawn: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Assign) and any(
            isinstance(p, ast.Call) and _last(p) in made for p in ast.walk(node.value)
        ):
            drawn.update(t.id for t in node.targets if isinstance(t, ast.Name))
    held: set[str] = set()
    ids: set[str] = set()
    for node in nodes:
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        value = peeled(node.value)
        if is_cut(node.value, held, drawn, ids, helpers):
            held.update(names)
        elif _is_id(value, ids):
            if _dotted(value) not in drawn:
                ids.update(names)
    return held, drawn, ids


def cutting_helpers(trees: list[ast.Module]) -> frozenset[str]:
    """Functions that return a piece of what they are given: `short(value)`."""
    found = set()
    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            given = {a.arg for a in node.args.args} - {"self", "cls"}
            if len(given) == 1 and any(
                isinstance(part, ast.Return)
                and part.value is not None
                and any(
                    isinstance(x, ast.Subscript) and is_cut(x, set(), set(), given)
                    for x in ast.walk(part.value)
                )
                for part in ast.walk(node)
            ):
                found.add(node.name)
    return frozenset(found)


def parents(function: ast.AST) -> dict[int, ast.AST]:
    return {
        id(child): node
        for node in ast.walk(function)
        for child in ast.iter_child_nodes(node)
    }


def _uses(function: ast.AST, name: str) -> list[ast.AST]:
    return [
        n
        for n in ast.walk(function)
        if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)
    ]


def only_looked_up(function: ast.AST, code: ast.AST) -> bool:
    """Whether a text is only compared with what is stored, never put anywhere."""
    above = parents(function)

    def compared(node: ast.AST) -> bool:
        while parent := above.get(id(node)):
            if isinstance(parent, ast.Compare):
                return True
            if isinstance(parent, ast.keyword):
                parent, node = above[id(parent)], parent
            if isinstance(parent, ast.Call) and node is not parent.func:
                if _last(parent) in _LOOKS_UP:
                    return True
            if isinstance(parent, ast.stmt):
                return False
            node = parent
        return False

    if compared(code):
        return True
    holder = above.get(id(code))
    if isinstance(holder, ast.Tuple | ast.List | ast.Set):
        code, holder = holder, above.get(id(holder))
    if isinstance(holder, ast.For) and holder.iter is code:
        target = holder.target
    elif isinstance(holder, ast.Assign) and len(holder.targets) == 1:
        target = holder.targets[0]
    else:
        return False
    if not isinstance(target, ast.Name):
        return False
    uses = _uses(function, target.id)
    return bool(uses) and all(compared(use) for use in uses)


# ── what a person reads ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Labels:
    """How a label says that what follows it is a number."""

    an_id: re.Pattern
    number: re.Pattern
    document: re.Pattern
    #: A number's own field, asked before the cut id takes its place.
    missing: re.Pattern

    @classmethod
    def read(cls, raw: dict) -> Labels:
        keys = ("id_label", "number_label", "document_label", "missing_number")
        return cls(*(re.compile(raw[key]) for key in keys))

    def says_number(self, label: str) -> bool:
        if self.an_id.search(label):
            return False
        return bool(self.number.search(label) or self.document.search(label))


# An id cut short where a template prints it.
_CUT_SHOWN = re.compile(
    r"""\b(?:\w+_)?id\b(?:["']\s*\]?)?(?:\s*\|\s*string)?\s*\)?"""
    r"""(?:\[\s*(?:-?\d+\s*:\s*-?\d*|:\s*-?\d+)\s*\]|\s*\|\s*truncate\s*\(\s*\d"""
    r"""|\s*\|\s*slice\s*\(\s*\d"""
    r"""|\??\.(?:slice|substring)\(-?\d|\.(?:r?split|r?partition)\([^)]*\)\[)"""
)
# Alpine writes what `x-text` says into the element: it is shown.
_X_TEXT = re.compile(r"""\bx-text=(?:"([^"]*)"|'([^']*)')""")
_SET_TO = re.compile(r"\{%-?\s*set\s+(\w+)\s*=")
# An attribute's value is not shown.
_ATTRIBUTE = re.compile(r"""[\w:@-]+=(?:"[^"]*"|'[^']*')""")
_OUTPUT = re.compile(r"\{\{|\{%")
_NOT_TEXT = re.compile(r"\{%.*?%\}|\{\{.*?\}\}|\{#.*?#\}|<[^>]*>|\{\{.*$|\{%.*$")
_CELL_LABEL = re.compile(r"""(?:table_cell|info_row|detail_row)\(\s*['"]([^'"]*)['"]""")
# 'Quote ' ~ quote.id, and in a script 'Quote ' + quote.id
_JOINED_LABEL = re.compile(r"""['"]([^'"]*)['"]\s*[~+]\s*\(*\s*[\w.?]*$""")
_HEADING = re.compile(r"<th\b[^>]*>(.*?)</th>", re.DOTALL | re.IGNORECASE)


def _visible(text: str) -> str:
    """What of a piece of template a person reads."""
    text = _ATTRIBUTE.sub("", text)
    words = " ".join(_NOT_TEXT.sub(" ", text).split())
    # Punctuation alone labels nothing, but a "#" does.
    if not re.search(r"[A-Za-z#]", words):
        labels = _CELL_LABEL.findall(text)
        words = labels[-1] if labels else ""
    return words


def _heading(lines: list[str], at: int) -> str:
    """The heading of the table column the line's cell stands in."""
    above = "\n".join(lines[: at + 1])
    table, row = above.rfind("<table"), above.rfind("<tr")
    if table < 0 or row < table:
        return ""
    headings = _HEADING.findall(above[table:])
    column = len(re.findall(r"<td\b", above[row:])) - 1
    return _visible(headings[column]) if 0 <= column < len(headings) else ""


def _label(lines: list[str], at: int, before: str, expression: str) -> str:
    """What stands directly in front of, or over, a printed value."""
    if joined := _JOINED_LABEL.search(expression):
        return joined[1]
    if said := _visible(before):
        return said
    above = "\n".join([*lines[:at], before])
    if above.rfind("<td") > above.rfind("</td>"):
        # In a table cell: what the cell says, else its column's heading.
        for line in reversed(above[above.rfind("<td") :].split("\n")):
            if said := _visible(line):
                return said
        return _heading(lines, at)
    for line in reversed([line for line in lines[:at] if line.strip()][-4:]):
        if said := _visible(line):
            return said
    return ""


def in_template(
    text: str, labels: Labels, helpers: frozenset[str] = frozenset()
) -> tuple[set[int], set[int]]:
    """Lines of a template that show an id cut short: (read as a number, others)."""
    numbered: set[int] = set()
    other: set[int] = set()
    lines = [
        _X_TEXT.sub(lambda m: ">{{ " + (m[1] or m[2] or "") + " }}<x", line)
        for line in text.splitlines()
    ]
    shown = _CUT_SHOWN
    if helpers:
        names = "|".join(sorted(map(re.escape, helpers)))
        shown = re.compile(
            f"{_CUT_SHOWN.pattern}"
            rf"|\b(?:{names})\(\s*[\w.]*id\b|\bid\b\s*\|\s*(?:{names})\b"
        )

    def judge(at: int, bare: str, start: int, expression: str) -> None:
        label = _label(lines, at, bare[:start], expression)
        read = not labels.an_id.search(label) and (
            labels.says_number(label) or bool(labels.missing.search(expression))
        )
        (numbered if read else other).add(at + 1)

    for at, line in enumerate(lines):
        bare = _ATTRIBUTE.sub("", line)
        for found in shown.finditer(bare):
            opened = [m.start() for m in _OUTPUT.finditer(bare, 0, found.start())]
            start = opened[-1] if opened else 0
            expression = bare[start : found.start()]
            if kept := _SET_TO.match(expression):
                # Judged where the name is printed, and by the name itself.
                uses = [
                    (n, later, m.start())
                    for n, later in enumerate(map(_shown_part, lines))
                    for m in re.finditer(rf"\{{\{{[^}}]*?\b{kept[1]}\b", later)
                ]
                if labels.says_number(kept[1]) or labels.missing.search(expression):
                    numbered.add(at + 1)
                elif uses:
                    for n, later, begins in uses:
                        judge(n, later, begins, later[begins:])
                else:
                    other.add(at + 1)
                continue
            judge(at, bare, start, expression)
    return numbered, other - numbered


def _shown_part(line: str) -> str:
    return _ATTRIBUTE.sub("", line)


def _own(node: ast.AST) -> Iterator[ast.AST]:
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            yield from _own(child)


def _missing(node: ast.AST, labels: Labels) -> bool:
    """Whether this is the number's own field: `ticket.number`."""
    return bool(labels.missing.search(f"{_named(peeled(node))} or"))


def _shown(
    value: ast.AST, above: dict[int, ast.AST], labels: Labels
) -> tuple[bool, bool]:
    """(read as a number, put into words or page data) of one cut id."""
    node, numbered, shown = value, False, False
    while parent := above.get(id(node)):
        if isinstance(parent, ast.BoolOp) and isinstance(parent.op, ast.Or):
            at = parent.values.index(node)  # type: ignore[arg-type]
            numbered = numbered or any(_missing(v, labels) for v in parent.values[:at])
            shown = shown or at > 0
        elif isinstance(parent, ast.IfExp) and node is not parent.test:
            other = parent.body if node is parent.orelse else parent.orelse
            numbered = numbered or _missing(other, labels)
        elif isinstance(parent, ast.FormattedValue):
            joined = above[id(parent)]
            values = joined.values  # type: ignore[attr-defined]
            at = values.index(parent)
            before = _text(values[at - 1]) if at else None
            numbered = numbered or bool(before and labels.says_number(before))
            shown, node = True, joined
            continue
        elif isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add):
            before = _text(parent.left)
            if before is not None:
                numbered = numbered or labels.says_number(before)
                shown = True
        elif isinstance(parent, ast.keyword):
            return numbered or labels.says_number(parent.arg or ""), True
        elif isinstance(parent, ast.Dict) and node in parent.values:
            key = _text(parent.keys[parent.values.index(node)]) or ""
            return numbered or labels.says_number(key), True
        elif isinstance(parent, ast.Call) and _last(parent) in _LOGS:
            return False, False
        elif isinstance(parent, ast.Call) and _last(parent) not in _SAME:
            return numbered, shown
        elif isinstance(parent, ast.stmt):
            if isinstance(parent, ast.Assign):
                target = _last(parent.targets[0])
                numbered = numbered or labels.says_number(target)
            return numbered, shown or numbered
        node = parent
    return numbered, shown


def in_python(
    tree: ast.Module,
    labels: Labels,
    made: frozenset[str],
    helpers: frozenset[str] = frozenset(),
) -> tuple[set[int], set[int]]:
    """The same for text made in Python: mails, timelines, page data."""
    numbered: set[int] = set()
    other: set[int] = set()
    scopes: list[ast.AST] = [tree]
    scopes += [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    for scope in scopes:
        nodes = list(_own(scope))
        held, drawn, ids = assigned(nodes, made, helpers)
        above = parents(scope)
        for node in nodes:
            called = isinstance(node, ast.Call) and _last(node) in helpers
            cut = (called or isinstance(node, ast.Subscript)) and is_cut(
                node, held, drawn, ids, helpers
            )
            if not cut and not (
                isinstance(node, ast.Name)
                and node.id in held
                and isinstance(node.ctx, ast.Load)
            ):
                continue
            read, shown = _shown(node, above, labels)
            if read:
                numbered.add(node.lineno)
            elif shown:
                other.add(node.lineno)
    return numbered, other - numbered


def in_app(app: App, raw: dict) -> dict[str, tuple[set[int], set[int]]]:
    """Every file of the app that shows an id cut short."""
    if "cut" not in app.cache:
        labels = Labels.read(raw)
        made = frozenset(raw["chance_calls"]) | {"uuid4"}
        helpers = cutting_helpers([m.tree for m in app.python if m.tree])
        found = {p: in_template(text, labels, helpers) for p, text in app.templates}
        for module in app.python:
            if module.tree:
                found[module.path] = in_python(module.tree, labels, made, helpers)
        app.cache["cut"] = {path: lines for path, lines in found.items() if any(lines)}
    return app.cache["cut"]  # type: ignore[return-value]
