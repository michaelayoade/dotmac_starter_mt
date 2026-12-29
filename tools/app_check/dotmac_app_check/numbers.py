"""Which columns hold a number, and where each gets it.

The proof is the result: every column of the app's freshly migrated database
that holds a number is answered in ``app-numbers.toml``, by a series the app
declares or by where else its value comes from. Python cannot list those columns
(migrations, SQL and triggers make them too), so they are read from the database.

Lines that show a sign of making a number are a help list for whoever answers,
not proof; one that fills a column said to come from outside is a difference.
"""

from __future__ import annotations

import ast
import re
import tomllib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from dotmac_app_check import cuts
from dotmac_app_check.mechanisms import counted_names
from dotmac_app_check.source import App, CheckFailed

_COMPOUND = (
    ast.If,
    ast.While,
    ast.For,
    ast.AsyncFor,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Module,
)


@dataclass(frozen=True)
class Sign:
    path: str
    #: The function or class it is written in; empty at the top of a file.
    inside: str
    sign: str
    line: int
    #: (table or "", column name) the line gives a value to.
    gives: frozenset[tuple[str, str]] = frozenset()
    #: The function, where it is named for what it makes: the value may leave
    #: through a return, so no write shows it.
    maker: str = ""
    #: The tables its file names, as a model or in SQL.
    near: frozenset[str] = frozenset()
    #: One added to what is not the highest there is: the place in a loop or in a
    #: list that starts empty there, or a row's own version raised in place.
    placed: bool = False

    @property
    def subject(self) -> str:
        return f"{self.path}::{self.inside}" if self.inside else self.path


class _Rules:
    def __init__(self, raw: dict) -> None:
        self.suffixes = tuple(raw["suffixes"])
        self.skip = set(raw["skip_dirs"])
        self.text = {
            sign: {
                suffix: re.compile(pattern, re.IGNORECASE)
                for suffix, pattern in by_suffix.items()
            }
            for sign, by_suffix in raw["text"].items()
        }
        self.sql = {
            sign: re.compile(pattern, re.IGNORECASE | re.DOTALL)
            for sign, pattern in raw["sql"].items()
        }
        self.number_name = re.compile(raw["number_name"])
        self.counted_name = re.compile(raw["counted_name"])
        self.stored_counter = re.compile(raw["stored_counter"])
        # What a value is made with, by sign.
        self.made_by = {
            "chance": frozenset(raw["chance_calls"]),
            "clock": frozenset(raw["clock_calls"]),
        }
        self.step_name = re.compile(raw["step_name"])
        self.quoted = re.compile(raw["quoted"])
        self.quoted_text = [re.compile(p) for p in raw["quoted_text"]]
        self.own_version = re.compile(raw["own_version"])
        self.owner_columns = frozenset(raw["owner_columns"])
        self.owner_tables = frozenset(raw["owner_tables"])
        self.maker_name = re.compile(raw["maker_name"])
        self.code_prefix = re.compile(raw["code_prefix"])
        self.column_name = re.compile(raw["column_name"])
        self.text_types = frozenset(raw["text_types"])
        self.number_types = frozenset(raw["number_types"])
        self.declaration = raw["declaration"]
        self.sources = frozenset(raw["column_sources"])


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


def _const(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def files(root: Path, rules: _Rules) -> Iterator[Path]:
    for path in sorted(root.rglob("*")):
        parts = path.relative_to(root).parts
        if (
            path.suffix not in rules.suffixes
            or path.name.endswith((".min.js", ".d.ts"))
            or any(p in rules.skip or p.startswith(".") for p in parts[:-1])
            or path.is_symlink()
            or not path.is_file()
        ):
            continue
        yield path


# ── signs in Python ───────────────────────────────────────────────────────────


def _spec(node: ast.FormattedValue) -> bool:
    """A format spec that pads with zeros, in any spelling."""
    spec = node.format_spec
    if not isinstance(spec, ast.JoinedStr) or not spec.values:
        return False
    first = _const(spec.values[0]) or ""
    if first == "0":
        return len(spec.values) > 1
    return bool(re.match(r"(?:[<>=^]?0\d|0[<>=^]|0$)", first))


def _pads(node: ast.AST) -> bool:
    if isinstance(node, ast.FormattedValue):
        return _spec(node)
    if isinstance(node, ast.Call):
        name = _last(node.func)
        values = [_const(a) for a in node.args]
        if name in {"zfill", "lpad"}:
            return True
        if name == "rjust":
            return "0" in values
        if name == "format" and isinstance(node.func, ast.Name) and len(values) == 2:
            return bool(re.match(r"[<>=^]?0", values[1] or ""))
        return False
    if isinstance(node, ast.BinOp):
        sides = [_const(node.left), _const(node.right)]
        if isinstance(node.op, ast.Add):
            return any(s and len(s) > 1 and set(s) == {"0"} for s in sides)
        if isinstance(node.op, ast.Mult):
            return "0" in sides
    # str(1000000 + n)[1:]
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
        return isinstance(node.value, ast.Call) and any(
            isinstance(inner, ast.Constant)
            and isinstance(inner.value, int)
            and inner.value >= 1000
            and str(inner.value)[0] == "1"
            for inner in ast.walk(node.value)
        )
    return False


def _width(node: ast.AST) -> int:
    """To how many figures `_pads` fills; many where it cannot be told."""
    spec: str | None = None
    if isinstance(node, ast.FormattedValue) and isinstance(node.format_spec, ast.expr):
        parts = getattr(node.format_spec, "values", [])
        spec = _const(parts[0]) if len(parts) == 1 else None
    elif isinstance(node, ast.Call) and _last(node.func) == "format":
        spec = _const(node.args[1])
    elif isinstance(node, ast.Call) and node.args:
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, int):
            return first.value
    match = re.fullmatch(r"(?:[<>=^]?0|0[<>=^])(\d+)d?", spec or "")
    return int(match[1]) if match else 99


#: Two figures hold a place (month 07, period 07); a running number needs more.
_PLACE = 2


def _one(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return node.value == 1 and node.value is not True
    return isinstance(node, ast.Name) and bool(re.match(r"[A-Z_]*STEP", node.id))


def _words(node: ast.AST) -> Iterator[str]:
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name):
            yield inner.id
        elif isinstance(inner, ast.Attribute):
            yield inner.attr
        elif isinstance(inner, ast.keyword) and inner.arg:
            yield inner.arg


def _targets(statement: ast.AST) -> list[str]:
    """Names the statement gives a value to: assigned, passed by name, keyed."""
    found: list[str] = []
    for node in ast.walk(statement):
        if isinstance(node, ast.Assign):
            found.extend(_last(t) for t in node.targets)
            found.extend(
                _const(t.slice) or ""
                for t in node.targets
                if isinstance(t, ast.Subscript)
            )
        elif isinstance(node, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
            found.append(_last(node.target))
        elif isinstance(node, ast.keyword) and node.arg:
            found.append(node.arg)
        elif isinstance(node, ast.Dict):
            found.extend(_const(k) or "" for k in node.keys if k is not None)
    return found


def _next_value(statement: ast.AST, rules: _Rules) -> bool:
    """A highest value, count, length, last or counter with one added."""
    if isinstance(statement, ast.AugAssign):
        return (
            isinstance(statement.op, ast.Add)
            and _one(statement.value)
            and bool(rules.stored_counter.search(_last(statement.target)))
        )
    adds = []
    for node in ast.walk(statement):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            if _one(node.left) or _one(node.right):
                adds.append(node)
        elif (
            isinstance(node, ast.Call)
            and _last(node.func) == "sum"
            and node.args
            and isinstance(node.args[0], ast.List | ast.Tuple)
            and any(_one(e) for e in node.args[0].elts)
        ):
            adds.append(node)
    if not adds:
        return False
    if any(rules.number_name.search(t) for t in _targets(statement)):
        return True
    if any(rules.counted_name.search(w) for add in adds for w in _words(add)):
        return True
    # Written straight into a text: f"SO-{n + 1}".
    return any(
        isinstance(node, ast.JoinedStr)
        and any(add is inner for add in adds for inner in ast.walk(node))
        and any(rules.code_prefix.search(_const(v) or "") for v in node.values)
        for node in ast.walk(statement)
    )


def _pairs(node: ast.AST) -> list[tuple[str, ast.AST]]:
    """(name given to, value) of what one node writes."""
    if isinstance(node, ast.Assign):
        return [
            (name, node.value)
            for target in node.targets
            for name in (
                _last(target),
                _const(target.slice) if isinstance(target, ast.Subscript) else None,
            )
            if name
        ]
    if isinstance(node, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
        return [(_last(node.target), node.value)] if node.value else []
    if isinstance(node, ast.keyword) and node.arg:
        return [(node.arg, node.value)]
    if isinstance(node, ast.Dict):
        return [
            (name, value)
            for key, value in zip(node.keys, node.values, strict=True)
            if key is not None and (name := _const(key))
        ]
    return []


# What a clock or random value is itself read for; any other attribute of a name
# is a field of a record, which was not made by chance.
_OF_A_VALUE = frozenset({"hex", "int", "year", "month", "day", "hour", "minute"})


def _by_call(node: ast.AST, calls: frozenset[str], tainted: set[str]) -> bool:
    # What a choice was made on is not what was chosen.
    asked = {
        id(part)
        for choice in ast.walk(node)
        if isinstance(choice, ast.IfExp)
        for part in ast.walk(choice.test)
    }
    called_on = {id(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}
    fields = {
        id(a.value)
        for a in ast.walk(node)
        if isinstance(a, ast.Attribute)
        and id(a) not in called_on
        and a.attr not in _OF_A_VALUE
    }
    for inner in ast.walk(node):
        if id(inner) in asked:
            continue
        if isinstance(inner, ast.Call):
            called = _dotted(inner.func)
            if called in calls or called.rsplit(".", 1)[-1] in calls:
                return True
        elif (
            isinstance(inner, ast.Name)
            and inner.id in tainted
            and id(inner) not in fields
        ):
            return True
    return False


def _called_code(
    statement: ast.AST,
    function: str,
    rules: _Rules,
    calls: frozenset[str],
    tainted: set[str],
) -> bool:
    """A random or clock value put in a number, code, reference or login."""
    for node in ast.walk(statement):
        pairs = [] if isinstance(node, ast.AugAssign) else _pairs(node)
        if isinstance(node, ast.JoinedStr):
            head = _const(node.values[0]) if node.values else None
            if head and rules.code_prefix.search(head):
                if _by_call(node, calls, tainted):
                    return True
        elif isinstance(node, ast.Return) and node.value:
            pairs = (
                [(function, node.value)] if rules.maker_name.search(function) else []
            )
        for name, value in pairs:
            if (
                rules.number_name.search(name) or rules.maker_name.search(name)
            ) and _by_call(value, calls, tainted):
                return True
    return False


#: Sign -> local names that hold a value made that way.
Tainted = dict[str, set[str]]


def _header(statement: ast.stmt) -> list[ast.AST]:
    """What a statement itself says, without the statements nested in it."""
    if not isinstance(statement, _COMPOUND):
        return [statement]
    if isinstance(statement, ast.If | ast.While):
        return [statement.test]
    if isinstance(statement, ast.For | ast.AsyncFor):
        return [statement.iter]
    if isinstance(statement, ast.With | ast.AsyncWith):
        return [i.context_expr for i in statement.items]
    if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
        return [*statement.decorator_list, *statement.args.defaults]
    return []


_INSERT = re.compile(r"insert\s+into\s+(?:\w+\.)?(\w+)\s*\(([^)]*)\)", re.IGNORECASE)


def _carries(value: ast.AST, sign: str, rules: _Rules, tainted: Tainted) -> bool:
    """Whether the made value of this kind is inside what is written."""
    if sign in rules.made_by:
        return _by_call(value, rules.made_by[sign], tainted[sign])
    for node in ast.walk(value):
        if sign == "padding" and _pads(node):
            return True
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            if sign == "next" and (_one(node.left) or _one(node.right)):
                return True
        if isinstance(node, ast.Call):
            called = _last(node.func)
            if sign == "database" and called in {"Sequence", "Identity", "nextval"}:
                return True
            if sign == "next" and called in {"incr", "sum"}:
                return True
        text = _const(node)
        if text is not None and sign in rules.sql and rules.sql[sign].search(text):
            return True
    return False


_IN_SQL = re.compile(
    r"\b(?:into|update|from|join)\s+(?:only\s+)?(?:\"?\w+\"?\.)?\"?(\w+)", re.IGNORECASE
)
_VALUES = re.compile(r"\s*(values\s*\(|select\s)", re.IGNORECASE)
_LIST_ENDS = re.compile(
    r"\b(?:from|where|union|returning|limit|(?:group|order)\s+by|on\s+conflict)\b|;",
    re.IGNORECASE,
)
# In a block of SQL: a name set to a value, and names a query fills.
_SET = re.compile(
    r"(?:\b(?:begin|then|else|loop)\s+)?(\w+)(?:\s+\w+)?\s*:=([^;]*)", re.IGNORECASE
)
_INTO = re.compile(
    r"\bselect\b([^;]*?)\binto\s+(?:strict\s+)?(\w+(?:\s*,\s*\w+)*)([^;]*)",
    re.IGNORECASE,
)
_MADE_SQL = r"random|uuid|md5\s*\(|\bnow\s*\(|clock_timestamp|nextval"


def _split(text: str, start: int, select: bool) -> list[str] | None:
    """The top-level comma parts of a VALUES tuple or SELECT list."""
    parts, depth, begun, quoted = [], 0, start, ""
    for at in range(start, len(text)):
        char = text[at]
        if quoted:
            quoted = "" if char == quoted else quoted
        elif char in "'\"":
            quoted = char
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif not depth and (char == ")" or (select and _LIST_ENDS.match(text, at))):
            return [*parts, text[begun:at]]
        elif not depth and char == ",":
            parts.append(text[begun:at])
            begun = at + 1
    return [*parts, text[begun:]] if select and not depth and not quoted else None


def _inserted(text: str, made_as: str = _MADE_SQL) -> Iterator[tuple[str, str]]:
    """(table, column) of each INSERT that may be given a made value.

    Only the columns whose own expression makes one; every column where the
    values cannot be lined up with them.
    """
    makes = re.compile(made_as, re.IGNORECASE | re.DOTALL)
    held = {m[1] for m in _SET.finditer(text) if makes.search(m[2])}
    for match in _INTO.finditer(text):
        if makes.search(match[1]) or makes.search(match[3]):
            held.update(re.findall(r"\w+", match[2]))
    if held:
        names = "|".join(rf"\b{name}\b" for name in sorted(held))
        makes = re.compile(f"{made_as}|{names}", re.IGNORECASE | re.DOTALL)
    for match in _INSERT.finditer(text):
        table = match[1]
        columns = [n.strip().strip('"') for n in match[2].split(",")]
        head = _VALUES.match(text, match.end())
        values = head and _split(text, head.end(), head[1].lower().startswith("select"))
        if values and len(values) == len(columns):
            pairs = zip(columns, values, strict=True)
            yield from ((table, c) for c, v in pairs if makes.search(v))
        else:
            yield from ((table, c) for c in columns)


def _texts(part: ast.AST) -> Iterator[str]:
    """Each text of the statement; an f-string as one, its values left open."""
    pieces: set[int] = set()
    for node in ast.walk(part):
        if isinstance(node, ast.JoinedStr):
            pieces.update(id(v) for v in node.values)
            yield "".join(_const(v) or "x" for v in node.values)
        elif id(node) not in pieces and (text := _const(node)) is not None:
            yield text


def _gives(
    part: ast.AST,
    tables: dict[str, str],
    sign: str,
    rules: _Rules,
    tainted: Tainted,
    stored: dict[str, set[tuple[str, str]]],
) -> frozenset[tuple[str, str]]:
    """What the made value is written to, with the table where it can be told.

    Only the names whose value holds the made value. Where none does (a value
    made inside SQL, a counter moved on), every name the statement writes.
    """
    written: list[tuple[str, str, ast.AST]] = []
    for node in ast.walk(part):
        table = tables.get(_last(node.func)) if isinstance(node, ast.Call) else None
        if table:
            written += [(table, k.arg, k.value) for k in node.keywords if k.arg]
    by_table = {id(value) for _, _, value in written}
    for node in ast.walk(part):
        written += [("", n, v) for n, v in _pairs(node) if id(v) not in by_table]
    carriers = {
        (table, name)
        for table, name, value in written
        if _carries(value, sign, rules, tainted)
    }
    texts = list(_texts(part))
    # Where the value is made inside an INSERT, the parameters handed to it are
    # not what was made.
    inserts = any(_INSERT.search(text) for text in texts)
    found = carriers or (
        set() if inserts else {(table, name) for table, name, _ in written}
    )
    # A local name the function puts into a row is written there.
    local = {
        n.id
        for n in ast.walk(part)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }
    for table, name in list(found):
        if not table and name in local and name in stored:
            found.remove((table, name))
            found |= stored[name]
    # Highest + 1 in SQL is told from a random key beside it.
    made_as = rules.sql["next"].pattern if sign == "next" else _MADE_SQL
    for text in texts:
        found.update(_inserted(text, made_as))
    return frozenset(found)


def _stored(body: list, tables: dict[str, str]) -> dict[str, set[tuple[str, str]]]:
    """Local name -> (table, column) it is put into as it stands."""
    out: dict[str, set[tuple[str, str]]] = {}
    for node in (n for statement in body for n in ast.walk(statement)):
        if isinstance(node, ast.Call) and (table := tables.get(_last(node.func))):
            for keyword in node.keywords:
                value = keyword.value
                if isinstance(value, ast.Subscript) and isinstance(
                    value.slice, ast.Slice
                ):
                    value = value.value
                if keyword.arg and isinstance(value, ast.Name):
                    out.setdefault(value.id, set()).add((table, keyword.arg))
    return out


def _flows(body: list, tables: dict[str, str]) -> dict[str, set[tuple[str, str]]]:
    """Local name -> (table or "", name) its value is written under.

    A column is named to be written: a keyword, an attribute, a key, the columns
    of an INSERT. A value handed on by position (a line of a report) names none.
    """
    direct: dict[str, set[tuple[str, str]]] = {}
    onward: dict[str, set[str]] = {}

    def names(value: ast.AST) -> set[str]:
        return {
            n.id
            for n in ast.walk(value)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
        }

    def put(value: ast.AST, *where: tuple[str, str]) -> None:
        for name in names(value):
            direct.setdefault(name, set()).update(where)

    for node in (n for statement in body for n in ast.walk(statement)):
        if isinstance(node, ast.Call):
            table = tables.get(_last(node.func), "")
            for keyword in node.keywords:
                if keyword.arg:
                    put(keyword.value, (table, keyword.arg))
            texts = [t for part in node.args for t in _texts(part)]
            if written := [pair for text in texts for pair in _inserted(text)]:
                put(node, *written)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if key is not None and (name := _const(key)):
                    put(value, ("", name))
        elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    for name in names(node.value) - {target.id}:
                        onward.setdefault(name, set()).add(target.id)
                elif isinstance(target, ast.Attribute):
                    put(node.value, ("", target.attr))
                elif isinstance(target, ast.Subscript) and (
                    key := _const(target.slice)
                ):
                    put(node.value, ("", key))

    def follow(name: str, seen: set[str]) -> set[tuple[str, str]]:
        found = set(direct.get(name, ()))
        for target in onward.get(name, set()) - seen:
            seen.add(target)
            found.add(("", target))
            found |= follow(target, seen)
        return found

    return {name: follow(name, {name}) for name in {*direct, *onward}}


def _from_nothing(function: ast.AST) -> tuple[set[str], set[str]]:
    """(counters, lists) of a function that start fixed or empty there.

    The name of a loop over places, or one given nothing but fixed values and
    `+= 1`. Given anything else as well (an argument, what a query found), or
    asked for until it is free, it is not one.
    """
    counters: set[str] = set()
    lists: set[str] = set()
    other = {n.arg for n in ast.walk(function) if isinstance(n, ast.arg)}

    def names(target: ast.AST) -> set[str]:
        return {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}

    def fixed(node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and isinstance(node.value, int)

    def places(loop: ast.AST) -> set[str]:
        """The name that counts in `for i, x in enumerate(rows)`, `range(n)`."""
        call, target = loop.iter, loop.target  # type: ignore[attr-defined]
        if not isinstance(call, ast.Call):
            return set()
        start = {k.arg: k.value for k in call.keywords}.get("start")
        if _last(call.func) == "enumerate" and isinstance(target, ast.Tuple):
            start = call.args[1] if len(call.args) > 1 else start
            return names(target.elts[0]) if start is None or fixed(start) else set()
        if _last(call.func) == "range" and call.args:
            if len(call.args) == 1 or fixed(call.args[0]):
                return names(target)
        return set()

    for node in ast.walk(function):
        if isinstance(node, ast.While):
            asked = [n.test for n in ast.walk(node) if isinstance(n, ast.If)]
            other |= {name for test in (node.test, *asked) for name in names(test)}
        elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
            counters |= (found := places(node))
            other |= names(node.target) - found
        elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    if isinstance(target, ast.Tuple | ast.List):
                        other |= names(target)
                elif fixed(node.value):
                    counters.add(target.id)
                elif isinstance(node.value, ast.List) and not node.value.elts:
                    lists.add(target.id)
                else:
                    other.add(target.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if not (isinstance(node.op, ast.Add) and _one(node.value)):
                other.add(node.target.id)
        elif isinstance(node, ast.NamedExpr):
            other |= names(node.target)
        elif isinstance(node, ast.Global | ast.Nonlocal):
            other.update(node.names)
        elif isinstance(node, ast.Call) and _last(node.func) == "extend":
            # A list filled from elsewhere is as long as what was there.
            other |= names(node.func)
        elif isinstance(node, ast.withitem) and node.optional_vars:
            other |= names(node.optional_vars)
    return counters - other, lists - other


def _raises_itself(part: ast.AST, rules: _Rules) -> bool:
    """`row.version += 1`, or the same row's version and one, written back to it.

    A version of the row itself: no other row is asked, so it is no highest one.
    Only for a field named for a version: `row.last_number += 1` keeps a counter.
    """
    if isinstance(part, ast.AugAssign):
        target, to = part.target, None
    elif isinstance(part, ast.Assign) and len(part.targets) == 1:
        target, value = part.targets[0], part.value
        if not (isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add)):
            return False
        if not _one(value.right):
            return False
        # `(row.version or 0) + 1`
        to = value.left
        if isinstance(to, ast.BoolOp) and isinstance(to.op, ast.Or):
            if not all(isinstance(v, ast.Constant) for v in to.values[1:]):
                return False
            to = to.values[0]
        if ast.unparse(to) != ast.unparse(target):
            return False
    else:
        return False
    return isinstance(target, ast.Attribute) and bool(
        rules.own_version.search(target.attr)
    )


def _placed(part: ast.AST, start: tuple[set[str], set[str]], rules: _Rules) -> bool:
    """Whether every one that is added is added to such a counter or list."""
    counters, lists = start
    if _raises_itself(part, rules):
        return True
    if isinstance(part, ast.AugAssign):
        return isinstance(part.target, ast.Name) and part.target.id in counters
    found = False
    for node in ast.walk(part):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)):
            continue
        for one, to in ((node.left, node.right), (node.right, node.left)):
            if not _one(one):
                continue
            by_name = isinstance(to, ast.Name) and to.id in counters
            by_length = (
                isinstance(to, ast.Call)
                and _dotted(to.func) == "len"
                and len(to.args) == 1
                and isinstance(to.args[0], ast.Name)
                and to.args[0].id in lists
            )
            if not (by_name or by_length):
                return False
            found = True
            break
    return found and not any(
        _last(n.func) in {"sum", "incr"}
        for n in ast.walk(part)
        if isinstance(n, ast.Call)
    )


# Filled with zeros to three figures or more.
_LONG_PERCENT = re.compile(r"%0(?:[3-9]|\d\d)\d*d")
_LONG_FORMAT = re.compile(r"\{\w*:(?:[<>=^]?0|0[<>=^])(?:[3-9]|\d\d)\d*d?\}")


def _quoted_text(text: str, rules: _Rules) -> Iterator[str]:
    for pattern in rules.quoted_text:
        yield from (match[1] for match in pattern.finditer(text))


def _quoted(tree: ast.AST, rules: _Rules) -> Iterator[tuple[str, int]]:
    """(name, line) of a field put behind a code's letters, or filled with zeros,
    and of a version that is given to a document as its number."""

    def fields(node: ast.AST) -> Iterator[str]:
        for inner in ast.walk(node):
            if isinstance(inner, ast.Attribute):
                yield inner.attr
            elif isinstance(inner, ast.Name):
                yield inner.id

    for node in ast.walk(tree):
        held: list[ast.AST] = []
        if text := _const(node):
            yield from ((name, node.lineno) for name in _quoted_text(text, rules))
        # A local name is only on its way, and a query only asks for the highest.
        local = isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr) and all(
            isinstance(t, ast.Name)
            for t in getattr(node, "targets", None) or [node.target]  # type: ignore
        )
        for name, value in () if local else _pairs(node):
            while (
                isinstance(value, ast.Call)
                and _dotted(value.func) in {"str", "int"}
                and value.args
            ):
                value = value.args[0]
            if (
                isinstance(value, ast.Attribute)
                and rules.own_version.search(value.attr)
                and rules.number_name.search(name)
                and not rules.step_name.search(name)
            ):
                yield value.attr, value.lineno
        if isinstance(node, ast.JoinedStr):
            before = ""
            for value in node.values:
                if isinstance(value, ast.FormattedValue):
                    long = _spec(value) and _width(value) > _PLACE
                    if long or rules.quoted.search(before):
                        held.append(value.value)
                    before = ""
                else:
                    before = _const(value) or ""
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
            before = "".join(t for t in map(_const, ast.walk(node.left)) if t)
            before = before.split("%", 1)[0] if isinstance(node.op, ast.Mod) else before
            long = isinstance(node.op, ast.Mod) and _LONG_PERCENT.search(
                _const(node.left) or ""
            )
            if long or rules.quoted.search(before):
                held.append(node.right)
        elif isinstance(node, ast.Call) and _pads(node):
            if _width(node) > _PLACE:
                held.append(node)
        elif isinstance(node, ast.Call) and _last(node.func) == "format":
            owner = node.func.value if isinstance(node.func, ast.Attribute) else node
            form = _const(owner) or ""
            if _LONG_FORMAT.search(form) or rules.quoted.search(form.split("{")[0]):
                held.extend(node.args)
                held.extend(k.value for k in node.keywords)
        for value in held:
            yield from ((name, node.lineno) for name in fields(value))


def _tables(tree: ast.Module) -> Iterator[tuple[str, str]]:
    """(class, table) of each model the file declares."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if isinstance(item, ast.Assign) and any(
                _last(t) == "__tablename__" for t in item.targets
            ):
                if table := _const(item.value):
                    yield node.name, table


def _near(
    tree: ast.Module, tables: dict[str, str], docstrings: set[int]
) -> Iterator[str]:
    """The tables a file names: a model used or imported, a table object, SQL."""
    for node in ast.walk(tree):
        if (name := _last(node)) in tables:
            yield tables[name]
        elif isinstance(node, ast.ImportFrom):
            yield from (tables[a.name] for a in node.names if a.name in tables)
        elif isinstance(node, ast.Call) and name.lower() == "table" and node.args:
            yield _const(node.args[0]) or ""
        elif id(node) not in docstrings and (text := _const(node)):
            yield from _IN_SQL.findall(text)


def _python_signs(
    path: str, tree: ast.Module, rules: _Rules, tables: dict[str, str]
) -> Iterator[Sign]:
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }

    near = frozenset(_near(tree, tables, docstrings))
    # `n = query.count()` then `n += 1`.
    bumped: set[int] = set()
    for function_ in ast.walk(tree):
        if isinstance(function_, ast.FunctionDef | ast.AsyncFunctionDef):
            held = counted_names(function_)
            bumped.update(
                id(n)
                for n in ast.walk(function_)
                if isinstance(n, ast.AugAssign)
                and isinstance(n.op, ast.Add)
                and _one(n.value)
                and isinstance(n.target, ast.Name)
                and n.target.id in held
            )

    def walk(body: list, inside, function: str, tainted: Tainted, stored, flows, start):
        for statement in body:
            if isinstance(
                statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ):
                name = f"{inside}.{statement.name}" if inside else statement.name
                own = statement.name if hasattr(statement, "args") else function
                rows = _stored(statement.body, tables)
                yield from walk(
                    statement.body,
                    name,
                    own,
                    {sign: set(names) for sign, names in tainted.items()},
                    rows,
                    _flows(statement.body, tables),
                    _from_nothing(statement),
                )
            for part in _header(statement):
                yield from look(
                    part,
                    statement.lineno,
                    inside,
                    function,
                    tainted,
                    stored,
                    flows,
                    start,
                )
            if isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value:
                # A row is not a made value because its key is one.
                row = isinstance(statement.value, ast.Call) and (
                    _last(statement.value.func) in tables
                )
                targets = (
                    statement.targets
                    if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                for sign, calls in rules.made_by.items():
                    if not row and _by_call(statement.value, calls, tainted[sign]):
                        tainted[sign].update(
                            t.id for t in targets if isinstance(t, ast.Name)
                        )
            if not isinstance(
                statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ):
                for field in ("body", "orelse", "finalbody"):
                    nested = getattr(statement, field, [])
                    yield from walk(
                        nested, inside, function, tainted, stored, flows, start
                    )
                for handler in getattr(statement, "handlers", []):
                    yield from walk(
                        handler.body, inside, function, tainted, stored, flows, start
                    )
                for case in getattr(statement, "cases", []):
                    yield from walk(
                        case.body, inside, function, tainted, stored, flows, start
                    )

    def look(part, line: int, inside, function, tainted: Tainted, stored, flows, start):
        found: set[str] = set()
        for node in ast.walk(part):
            if _pads(node):
                found.add("padding")
            if isinstance(node, ast.Call):
                called = _last(node.func)
                if called in {"Sequence", "Identity"} or called == "nextval":
                    found.add("database")
                if called == "incr":
                    found.add("next")
            text = _const(node)
            if text is not None and id(node) not in docstrings:
                found.update(s for s, p in rules.sql.items() if p.search(text))
        placed = "next" not in found and _placed(part, start, rules)
        if _next_value(part, rules) or id(part) in bumped:
            found.add("next")
        for sign, calls in rules.made_by.items():
            if _called_code(part, function, rules, calls, tainted[sign]):
                found.add(sign)
        for sign in sorted(found):
            if isinstance(part, ast.AugAssign) and isinstance(part.target, ast.Name):
                # A local counter is a number only where it is written.
                gives = frozenset(flows.get(part.target.id, ()))
            else:
                gives = _gives(part, tables, sign, rules, tainted, stored)
            if sign == "database":
                # A sequence value held in a name, written further on.
                gives |= {p for _, n in gives for p in flows.get(n, ())}
            maker = (
                function
                if sign in {"padding", "next", *rules.made_by}
                and rules.maker_name.search(function)
                else ""
            )
            yield Sign(
                path, inside, sign, line, gives, maker, near, placed and sign == "next"
            )

    yield from walk(
        tree.body,
        "",
        "",
        {sign: set() for sign in rules.made_by},
        {},
        _flows(tree.body, tables),
        (set(), set()),
    )


def _text_signs(path: str, text: str, suffix: str, rules: _Rules) -> Iterator[Sign]:
    for number, line in enumerate(text.splitlines(), 1):
        for sign, by_suffix in rules.text.items():
            pattern = by_suffix.get(suffix.lstrip("."))
            if pattern and pattern.search(line):
                yield Sign(path, "", sign, number)


# ── columns ──────────────────────────────────────────────────────────────────


def holds_number(column: dict, rules: _Rules) -> bool:
    """Whether a database column holds a number of its own.

    One that a sequence or a trigger fills always does. Otherwise it is a text or
    whole-number column that is named for one, or is unique text, and does not
    point at another table (that would be the other table's number).
    """
    if column["sequenced"] or column["set_by_trigger"]:
        return True
    text = column["type"] in rules.text_types
    if column["foreign_key"] or not (text or column["type"] in rules.number_types):
        return False
    return bool(rules.column_name.search(column["name"])) or (text and column["unique"])


# ── the app's answers ────────────────────────────────────────────────────────


_KEYS = frozenset({"name", "series", "source", "reason"})


def declaration(app: App, rules: _Rules) -> tuple[dict, str]:
    """(columns as the app states them, where its series are declared)."""
    name = rules.declaration
    try:
        data = tomllib.loads(app.read(name))
    except tomllib.TOMLDecodeError as error:
        raise CheckFailed(f"{name} is not readable: {error}") from error
    if extra := set(data) - {"series_codes", "column"}:
        raise CheckFailed(f"{name}: unknown {sorted(extra)}")
    stated: dict[str, dict] = {}
    for entry in data.get("column", []):
        key = entry.get("name", "")
        series, source = entry.get("series"), entry.get("source")
        if extra := set(entry) - _KEYS:
            raise CheckFailed(f"{name}: column {key!r}: unknown {sorted(extra)}")
        if not key or key in stated or bool(series) == bool(source):
            raise CheckFailed(f"{name}: column {key!r} needs one series or one source")
        if isinstance(series, list) and not all(
            isinstance(code, str) and code for code in series
        ):
            raise CheckFailed(f"{name}: column {key!r}: series names are texts")
        if source and (
            source not in rules.sources or not str(entry.get("reason", "")).strip()
        ):
            raise CheckFailed(f"{name}: column {key!r} needs a known source and why")
        stated[key] = entry
    return stated, data.get("series_codes", "")


def series_codes(app: App, where: str) -> frozenset[str]:
    """The codes of the declaration ``path::Name`` the app points at."""
    if not where:
        return frozenset()
    path, _, name = where.partition("::")
    try:
        tree = ast.parse(app.read(path))
    except SyntaxError as error:
        raise CheckFailed(f"{path} cannot be parsed: {error.msg}") from error
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == name:
            return frozenset(
                code
                for item in node.body
                if isinstance(item, ast.Assign) and (code := _const(item.value))
            )
    raise CheckFailed(f"series_codes: no class {name!r} in {path}")


def read(app: App, raw: dict) -> tuple[tuple[Sign, ...], tuple[str, ...]]:
    """(maker lines, files that cannot be read)."""
    # Read once an app: the check, the help list and the job's verdict ask.
    if "numbers" not in app.cache:
        rules = _Rules(raw)
        texts: list[tuple[str, str, str, ast.Module | None]] = []
        unreadable: list[str] = []
        for path in files(app.root, rules):
            name = path.relative_to(app.root).as_posix()
            try:
                text = path.read_text("utf-8")
                tree = ast.parse(text) if path.suffix == ".py" else None
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
                unreadable.append(name)
                continue
            texts.append((name, path.suffix, text, tree))
        tables = dict(pair for *_, tree in texts if tree for pair in _tables(tree))
        signs: list[Sign] = []
        quoted: list[Sign] = []
        for name, suffix, text, tree in texts:
            near: frozenset[str] = frozenset()
            if tree is None:
                signs.extend(_text_signs(name, text, suffix, rules))
                places = [
                    (field, number)
                    for number, line in enumerate(text.splitlines(), 1)
                    for field in _quoted_text(line, rules)
                ]
            else:
                signs.extend(_python_signs(name, tree, rules, tables))
                if places := list(_quoted(tree, rules)):
                    near = frozenset(_near(tree, tables, set()))
            for field, line_number in places:
                gives = frozenset({("", field)})
                quoted.append(Sign(name, "", "quoted", line_number, gives, "", near))
        app.cache["numbers"] = (tuple(signs), tuple(unreadable))
        app.cache["quoted"] = tuple(quoted)
    return app.cache["numbers"]  # type: ignore[return-value]


def _made(table: str, column: str, signs: tuple[Sign, ...]) -> Sign | None:
    """A line that writes a made value to this column.

    Where the line does not tell the table, it is one its file names; a file that
    names no table at all may be writing to any.
    """
    for sign in signs:
        for owner, name in sign.gives:
            if name != column:
                continue
            if owner == table:
                return sign
            # A bare "code" or "number" says nothing without its table.
            if not owner and "_" in name:
                if table in sign.near or not sign.near:
                    return sign
    return None


def _named(table: str, column: str, signs: tuple[Sign, ...]) -> Sign | None:
    """A maker named for this column, in a file that works with its table."""
    if "_" not in column:
        return None
    ends = re.compile(rf"(^|_){re.escape(column)}s?$")
    for sign in signs:
        if table in sign.near and sign.maker and ends.search(sign.maker):
            return sign
    return None


def _unproven(column: dict, rules: _Rules) -> str:
    """Why the database does not show that a column counts within its parent.

    It does when one unique rule covers exactly a reference to a parent, always
    filled, and the column. A tenant or organisation beside the parent changes
    nothing, and alone it is no parent: a document number counts within one too.
    """
    if column["type"] not in rules.number_types or column["sequenced"]:
        return "not a whole number counted within a parent"
    if not rules.step_name.search(column["name"]):
        return "not named for what is counted within a parent"
    parents = [
        set(names) - rules.owner_columns
        for table, names in column.get("refers") or ()
        if table not in rules.owner_tables
    ]
    for beside in column.get("unique_beside") or ():
        names = {name for name, _ in beside} - rules.owner_columns
        if names and names in parents and all(filled for _, filled in beside):
            return ""
    return "no unique rule over its parent and itself"


def number_columns(app: App, raw: dict) -> list[str] | None:
    """The columns to answer for, or None when the database was not read."""
    found = app.cache.get("columns")
    if found is None:
        return None
    rules = _Rules(raw)
    return sorted(
        f"{c['schema']}.{c['table']}.{c['name']}"
        for c in found  # type: ignore[attr-defined]
        if holds_number(c, rules)
    )


def differences(
    app: App, raw: dict, demo: frozenset[str] = frozenset()
) -> list[tuple[str, str, int, str]]:
    """(rule, subject, count, detail) of what the app has not accounted for."""
    rules = _Rules(raw)
    signs, unreadable = read(app, raw)
    # What a script of demo data makes up is no issuing where the value comes
    # from outside; in a column a series fills, it is.
    by_app = tuple(s for s in signs if s.path not in demo)
    # A series is asked with a date, so the clock in such a line is not a sign.
    beside_series = tuple(s for s in signs if s.path in demo or s.sign != "clock")
    # One more than the highest is no key; a place in a list may be.
    highest = tuple(s for s in by_app if s.sign == "next" and not s.placed)
    raised = tuple(
        s
        for s in by_app
        if s.placed and any(rules.own_version.search(name) for _, name in s.gives)
    )
    but_counted = tuple(s for s in by_app if s.sign != "next")
    quoted: tuple[Sign, ...] = app.cache["quoted"]  # type: ignore[assignment]
    facts = {
        f"{c['schema']}.{c['table']}.{c['name']}": c
        for c in app.cache.get("columns") or ()  # type: ignore[attr-defined]
    }
    stated, where = declaration(app, rules)
    found = [("unreadable", n, 1, "cannot be read or parsed") for n in unreadable]
    for path, (numbered, other) in sorted(cuts.in_app(app, raw).items()):
        if numbered:
            detail = "shows an id cut short as a number"
            found.append(("cut-id", path, len(numbered), detail))
        if other:
            detail = "shows an id cut short; not counted"
            found.append(("cut-id-shown", path, len(other), detail))
    codes = series_codes(app, where)
    for name, entry in sorted(stated.items()):
        series = entry.get("series")
        if series:
            # A column may be filled by several series.
            for code in series if isinstance(series, list) else [series]:
                if code not in codes:
                    found.append(("series-unknown", name, 1, f"no series {code}"))
            *_, table, column = name.split(".")
            if line := _made(table, column, beside_series):
                detail = f"{line.path} line {line.line}"
                found.append(("made-value", name, 1, detail))
            continue
        *_, table, column = name.split(".")
        if entry["source"] == "version-of-parent":
            # It is counted by hand, within its parent, and only counted.
            if name in facts:
                if why := _unproven(facts[name], rules):
                    found.append(("version-unproven", name, 1, why))
            line = _named(table, column, but_counted)
            line = line or _made(table, column, (*but_counted, *quoted))
        else:
            # A technical key is not held to every line that makes one, but a
            # function named for it making it by hand is not believed either.
            line = _named(table, column, signs)
            if entry["source"] != "technical-key":
                line = line or _made(table, column, by_app)
            else:
                line = line or _made(table, column, highest)
                # Its own version, unless it is quoted: then it counts documents.
                if line is None and _made(table, column, raised):
                    line = _made(table, column, quoted)
        if line:
            detail = f"{line.path} line {line.line}"
            found.append(("made-value", name, 1, detail))
    columns = number_columns(app, raw)
    if columns is None:
        return found
    for name in sorted(set(columns) - set(stated)):
        found.append(("column", name, 1, "no series and no outside source stated"))
    for name in sorted(set(stated) - set(columns)):
        found.append(("declaration-stale", name, 1, "no such number column"))
    return found


def declared_by_kind(app: App, raw: dict) -> str:
    """How many the app has declared, by kind: a long list of outsiders shows."""
    stated, _ = declaration(app, _Rules(raw))
    kinds = Counter(e.get("source") or "series" for e in stated.values())
    return ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items()))
