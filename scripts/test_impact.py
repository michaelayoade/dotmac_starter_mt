#!/usr/bin/env python3
# script-kind: developer-check
"""What a change touches among the tests. Standard library and git only.

    python3 -I scripts/test_impact.py --repo PATH --base A --head B [--also PATH]
    python3 -I scripts/test_impact.py --repo PATH --plan app/x.py::function \\
        table:name value:old-text

It runs on one thread, reads each commit once, and stops searching after
--seconds (55): what it did not search is named, not reported as empty.

One line per finding: section, file:line, what, why (tab separated); --json FILE
for everything. It finds and excuses nothing: an empty section says "nothing
found by these searches", and it never says which tests may be left out.

With a range it also lists every change to what stands for an expectation: test
files, shared test kits, conftest, golden, data and baseline files, pytest and
coverage settings, and application constants the tests read. Comments,
formatting, docstrings and purely new tests are left out; what cannot be read is
listed as such. It gives a digest of that list. The independent reader signs it
in the impact note with one line::

    YES <commit> base:<base> list:<digest> author:<name> reader:<name>

The digest is made of file, name, the changed lines and the whole new content of
what changed, without line numbers.
Exit 0 whatever is found; 2 when something cannot be read.
"""

from __future__ import annotations

import argparse
import ast
import configparser
import difflib
import hashlib
import json
import os
import re
import subprocess  # nosec B404 - read-only git calls
import sys
import time
import tomllib
from pathlib import Path

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

SECTIONS = (
    "expectation",
    "reaches",
    "fixture",
    "mock",
    "stand-in",
    "pinned",
    "parameter",
    "dependant",
    "no-test",
)
#: search lines printed per section; the rest stand in the JSON
SHOWN = 25
BLIND = (
    "blind spots: getattr and other names built at run time, strings assembled "
    "from parts, numbers, entry points, plugins loaded by name, other "
    "repositories not named with --also; not on the list: test commands in "
    "Makefile and CI, application data files, values a function works out"
)
TEXT_SUFFIXES = (".py", ".json", ".toml", ".yaml", ".yml", ".txt", ".html", ".ini")
#: files that only record history or resolved versions
NOT_PINS = re.compile(r"(^|/)(CHANGELOG[^/]*|[^/]*\.lock|package-lock\.json)$|\.md$")
QUOTED = re.compile(r"""["']([^"'\n]{4,120})["']""")
TOKEN = re.compile(r"[\w+/:.{}-]+")
WORD = re.compile(r"\w+")
#: words too ordinary to say anything when they stand alone
COMMON = frozenset(
    "actions active amount apply approve back cancel check clear close config "
    "content create created delete description detail details error export "
    "filter import label message method number options page reason record "
    "remove result save search status submit summary title total update updated "
    "value values".split()
)


def git(repo: Path, *arguments: str, ok: tuple[int, ...] = (0,)) -> str:
    done = subprocess.run(  # nosec B603 B607 - fixed program
        ["git", "-C", str(repo), *arguments],
        capture_output=True,
        check=False,
    )
    if done.returncode not in ok:
        said = done.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"git {arguments[0]}: {said[:300]}")
    return done.stdout.decode("utf-8", "replace")


def blobs(repo: Path, commit: str, paths: list[str]) -> dict[str, str]:
    """Many files of one commit, in one git process."""
    if not paths:
        return {}
    done = subprocess.run(  # nosec B603 B607 - fixed program
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input="".join(f"{commit}:{path}\n" for path in paths).encode(),
        capture_output=True,
        check=True,
    )
    data, at, found = done.stdout, 0, {}
    for path in paths:
        end = data.index(b"\n", at)
        header = data[at:end].split()
        at = end + 1
        if header[-1] == b"missing":
            continue
        size = int(header[-1])
        found[path] = data[at : at + size].decode("utf-8", "replace")
        at += size + 1
    return found


def specific(word: str) -> bool:
    """A word that can be searched for on its own without finding only noise."""
    if any(mark in word for mark in "_./-:"):
        return len(word) >= 5
    return len(word) >= 8 and word.lower() not in COMMON


def test_side(path: str) -> bool:
    parts = path.split("/")
    return (
        "tests" in parts[:-1]
        or parts[-1] == "conftest.py"
        or bool(re.fullmatch(r"test_\w+\.py", parts[-1]))
    )


def parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except (SyntaxError, ValueError):
        return None


def module_names(path: str) -> list[str]:
    parts = path.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    names = [".".join(parts)]
    if "src" in parts:
        names.append(".".join(parts[parts.index("src") + 1 :]))
    return [name for name in names if name]


def imports_of(tree: ast.Module, path: str) -> set[str]:
    package = module_names(path)[-1].split(".")
    if not path.endswith("__init__.py"):
        package = package[:-1]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            stem = package[: len(package) - node.level + 1] if node.level else []
            base = ".".join([*stem, *(node.module or "").split(".")]).strip(".")
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


def definitions(tree: ast.Module | None) -> dict[str, ast.AST]:
    """Functions, classes and methods by dotted name."""
    found: dict[str, ast.AST] = {}
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, kinds):
                found[prefix + node.name] = node
                if isinstance(node, ast.ClassDef):
                    walk(node.body, f"{prefix}{node.name}.")

    if tree:
        walk(tree.body, "")
    return found


def parameters(node: ast.AST) -> set[str]:
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return set()
    a = node.args
    return {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)} - {"self", "cls"}


def members(node: ast.ClassDef) -> set[str]:
    return {
        item.name
        for item in node.body
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
        and not item.name.startswith("__")
    }


def strings(node: ast.AST) -> set[str]:
    return {
        n.value
        for n in ast.walk(node)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


def containers(tree: ast.Module | None) -> list[set[str]]:
    """The string members of every literal dict, list, tuple and set."""
    found = []
    for node in ast.walk(tree) if tree else ():
        if isinstance(node, ast.Dict):
            items = node.keys
        elif isinstance(node, ast.List | ast.Tuple | ast.Set):
            items = node.elts
        else:
            continue
        said = {
            i.value
            for i in items
            if isinstance(i, ast.Constant) and isinstance(i.value, str)
        }
        if said:
            found.append(said)
    return found


class Change:
    """What the diff (or the plan) changes, as names to search for."""

    def __init__(self) -> None:
        self.files: list[str] = []
        self.modules: set[str] = set()
        self.names: dict[str, str] = {}  # changed definition -> its file
        self.classes: dict[str, set[str]] = {}  # "file::Class" -> methods
        self.removed_parameters: dict[str, set[str]] = {}
        self.old_values: set[str] = set()
        self.text: dict[str, str] = {}  # value searched as text -> its kind
        #: (new members, members it already had) of one literal container
        self.grown: list[tuple[set[str], set[str]]] = []

    def python(self, path: str, before: str, after: str, only: str = "") -> None:
        old, new = parse(before), parse(after)
        self.modules.update(module_names(path))
        was, now = definitions(old), definitions(new)
        changed = {
            name
            for name in was.keys() | now.keys()
            if (only and name == only)
            or (
                not only
                and (
                    name not in was
                    or name not in now
                    or ast.dump(was[name]) != ast.dump(now[name])
                )
            )
        }
        for name in changed:
            node = now.get(name) or was[name]
            simple = name.rsplit(".", 1)[-1]
            if not simple.startswith("__"):
                self.names[simple] = path
            if name in was and name in now:
                gone = parameters(was[name]) - parameters(now[name])
                if gone:
                    self.removed_parameters.setdefault(simple, set()).update(gone)
            owner = name.rsplit(".", 1)[0] if "." in name else name
            holder = now.get(owner)
            if isinstance(holder, ast.ClassDef) and members(holder):
                self.classes[f"{path}::{owner}"] = members(holder)
            self._named_as_text(node)
        if old and new:
            self.old_values.update(
                value for value in strings(old) - strings(new) if distinctive(value)
            )
            before_all = set().union(*containers(old), set())
            earlier = containers(old)
            for said in containers(new):
                fresh = said - before_all
                if not fresh:
                    continue
                for had in earlier:
                    if len(had & said) >= 3:
                        self.grown.append((fresh, had & said))

    def _named_as_text(self, node: ast.AST) -> None:
        for inner in ast.walk(node):
            if isinstance(inner, ast.Assign) and any(
                getattr(t, "id", "") == "__tablename__" for t in inner.targets
            ):
                for value in strings(inner.value):
                    self.text[value] = "table"
            if not isinstance(inner, ast.Call):
                continue
            first = inner.args[0] if inner.args else None
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                continue
            called = getattr(inner.func, "attr", getattr(inner.func, "id", ""))
            value = first.value
            if called in ("get", "post", "put", "patch", "delete") and value[:1] == "/":
                if len(value) > 3:
                    self.text[value] = "route"
            elif called in ("create_table", "add_column", "alter_column", "drop_table"):
                self.text[value] = "table"
            elif value.endswith(".html"):
                self.text[value] = "template"

    def other(self, path: str, removed: list[str], added: list[str]) -> None:
        was = {v for line in removed for v in QUOTED.findall(line)}
        now = {v for line in added for v in QUOTED.findall(line)}
        self.old_values.update(v for v in was - now if distinctive(v))
        if "templates/" in path:
            self.text[path.split("templates/", 1)[1]] = "template"


def distinctive(value: str) -> bool:
    """Worth searching for: a version, an id, a path, not an ordinary word."""
    return (
        5 <= len(value) <= 120
        and "\n" not in value
        and " " not in value
        and bool(re.search(r"[0-9._/:-]", value))
    )


def diff_lines(repo: Path, base: str, head: str, path: str) -> tuple[list, list]:
    said = git(repo, "diff", "-U0", "--no-renames", base, head, "--", path)
    removed = [x[1:] for x in said.splitlines() if x[:1] == "-" and x[:3] != "---"]
    added = [x[1:] for x in said.splitlines() if x[:1] == "+" and x[:3] != "+++"]
    return removed, added


def changed_paths(repo: Path, base: str, head: str) -> list[tuple[str, str]]:
    said = git(repo, "diff", "-z", "--name-status", "--no-renames", base, head)
    it = iter(said.split("\0")[:-1])
    return list(zip(it, it, strict=True))


# --- changed expectations --------------------------------------------------
#
# Every change to what existed at the base and can decide what a test says is
# listed. Recognising an assert, a skip or a case only names the line; it is
# never the condition for being on the list. Left out: comments, formatting,
# docstrings and purely new test functions.

_SKIPS = re.compile(r"\b(skip|skipif|xfail|importorskip)\b")
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: files that are pytest or coverage settings, whole or in part
SETTINGS = ("pytest.ini", "tox.ini", "setup.cfg", ".coveragerc", "pyproject.toml")
_JS_TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")


def expectation_file(path: str) -> bool:
    *folders, name = path.split("/")
    return (
        test_side(path)
        # shared test kits inside packages
        or "testing" in folders
        or name == "testing.py"
        # golden files and recorded snapshots; a module that is merely called
        # snapshot (a model, a migration) stays application code
        or "golden" in path.lower()
        or "snapshots" in folders
        or ("snapshot" in name.lower() and not name.endswith(".py"))
        or "baseline" in name
        or name in SETTINGS
        or name == "known_results.toml"
        or name == "failure_classes.toml"
        or bool(re.fullmatch(r"\w+_test\.py", name) or _JS_TEST.search(name))
    )


def _listed_when_new(path: str) -> bool:
    """A file that did not exist, and yet changes what existing tests say."""
    name = path.rsplit("/", 1)[-1]
    return (
        name == "conftest.py"
        or name in SETTINGS
        or "baseline" in name
        or name == "known_results.toml"
    )


def _bare(node: ast.AST) -> ast.AST:
    """Without docstrings, which are comments, unless they hold examples."""
    for inner in ast.walk(node):
        body = getattr(inner, "body", None)
        if not isinstance(inner, (ast.Module, ast.ClassDef, *_FUNCTIONS)):
            continue
        first = body[0] if body else None
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
            and ">>>" not in first.value.value
        ):
            inner.body = body[1:] or [ast.Pass()]
    return node


def _units(tree: ast.Module) -> dict[str, list[ast.AST]]:
    """What a module states, one entry per name; a second definition adds."""
    found: dict[str, list[ast.AST]] = {}

    def put(name: str, node: ast.AST) -> None:
        found.setdefault(name, []).append(node)

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, _FUNCTIONS):
                put(prefix + node.name, node)
            elif isinstance(node, ast.ClassDef):
                head = ast.ClassDef(
                    name=node.name,
                    bases=node.bases,
                    keywords=node.keywords,
                    body=[ast.Pass()],
                    decorator_list=node.decorator_list,
                    type_params=[],
                )
                put(prefix + node.name, ast.fix_missing_locations(head))
                walk(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                targets = getattr(node, "targets", None) or [node.target]
                put(prefix + ", ".join(ast.unparse(t) for t in targets), node)
            elif isinstance(node, ast.Import | ast.ImportFrom):
                for alias in node.names:
                    one = (
                        ast.ImportFrom(node.module, [alias], node.level)
                        if isinstance(node, ast.ImportFrom)
                        else ast.Import([alias])
                    )
                    bound = alias.asname or alias.name
                    put(f"{prefix}import {bound}", ast.fix_missing_locations(one))
            elif not isinstance(node, ast.Pass):
                put(prefix + ast.unparse(node).splitlines()[0][:80], node)

    walk(tree.body, "")
    return found


def _purely_new_test(name: str, units: dict[str, list[ast.AST]]) -> bool:
    """A new test function, or a new class that holds nothing but tests."""
    node = units[name][-1]
    if len(units[name]) != 1:
        return False
    if isinstance(node, _FUNCTIONS):
        return node.name.startswith("test_")
    if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
        return all(
            other.rsplit(".", 1)[-1].startswith("test_")
            and isinstance(units[other][-1], _FUNCTIONS)
            for other in units
            if other.startswith(f"{name}.")
        )
    return False


def _text(nodes: list[ast.AST]) -> str:
    return "\n".join(ast.unparse(n) for n in nodes)


def _moved(was: str, now: str) -> tuple[str, str]:
    """The lines that went and the lines that came."""
    old, new = was.splitlines(), now.splitlines()
    gone: list[str] = []
    came: list[str] = []
    for tag, i, j, k, m in difflib.SequenceMatcher(
        None, old, new, autojunk=False
    ).get_opcodes():
        if tag != "equal":
            gone += [x.strip() for x in old[i:j]]
            came += [x.strip() for x in new[k:m]]
    return " | ".join(gone), " | ".join(came)


def _label(name: str, was: list[ast.AST], now: list[ast.AST]) -> str:
    """What kind of change it looks like. Only a name for the line."""
    node = (was or now)[-1]
    simple = name.rsplit(".", 1)[-1]
    if any(_is_fixture(n) for n in [*was, *now]):
        return "fixture removed" if not now else "fixture"
    if not now:
        return "removed"
    before = [s for n in was for s in _skips(n)]
    after = [s for n in now for s in _skips(n)]
    if _difference(before, after)[1]:
        return "skipped"
    if not was:
        return "added"
    if _difference(
        [s for n in was for s in _asserts(n)], [s for n in now for s in _asserts(n)]
    )[0]:
        return "assert"
    if [c for n in was for c in _cases(n)] != [c for n in now for c in _cases(n)]:
        return "cases"
    if isinstance(node, ast.ClassDef):
        return "class"
    if isinstance(node, _FUNCTIONS):
        return "test" if simple.startswith("test_") else "helper"
    if name.startswith("import ") or ".import " in name:
        return "import"
    if isinstance(node, ast.Assign | ast.AnnAssign):
        return "constant"
    return "statement"


def _asserts(node: ast.AST) -> list[str]:
    found = []
    for inner in ast.walk(node):
        if isinstance(inner, ast.Assert):
            found.append(f"assert {ast.unparse(inner.test)}")
        elif isinstance(inner, ast.Call):
            called = getattr(inner.func, "attr", getattr(inner.func, "id", ""))
            if called in ("raises", "warns") or called.startswith("assert"):
                found.append(ast.unparse(inner))
    return found


def _skips(node: ast.AST) -> list[str]:
    marks = [ast.unparse(d) for d in getattr(node, "decorator_list", [])]
    calls = [
        ast.unparse(inner)
        for inner in ast.walk(node)
        if isinstance(inner, ast.Call) and _SKIPS.search(ast.unparse(inner.func))
    ]
    return [m for m in marks if _SKIPS.search(m)] + calls


def _cases(node: ast.AST) -> list[str]:
    return [
        ast.unparse(mark)
        for mark in getattr(node, "decorator_list", [])
        if isinstance(mark, ast.Call) and "parametrize" in ast.unparse(mark.func)
    ]


def _is_fixture(node: ast.AST) -> bool:
    return any("fixture" in ast.unparse(d) for d in getattr(node, "decorator_list", []))


def _difference(was: list[str], now: list[str]) -> tuple[list[str], list[str]]:
    left, right = list(was), []
    for item in now:
        if item in left:
            left.remove(item)
        else:
            right.append(item)
    return left, right


def _row(path: str, test: str, kind: str, old: str, new: str, state: str = "") -> dict:
    """`state` fixes the whole new content, so that where a line stands counts."""
    return {
        "file": path,
        "test": test,
        "kind": kind,
        "old": old,
        "new": new,
        "state": hashlib.sha256(state.encode()).hexdigest()[:16],
    }


def expectations_python(path: str, before: str, after: str) -> list[dict] | None:
    """One row per changed name; None when either side cannot be read."""
    old, new = parse(before), parse(after)
    if old is None or new is None:
        return None
    was, now = _units(_bare(old)), _units(_bare(new))
    found = []
    for name in [*was, *(n for n in now if n not in was)]:
        left, right = was.get(name, []), now.get(name, [])
        a, b = _text(left), _text(right)
        if a == b or (not left and _purely_new_test(name, now)):
            continue
        # methods of a class that is new and only tests
        owner = name.rsplit(".", 1)[0]
        if not left and owner != name and owner not in was and owner in now:
            if _purely_new_test(owner, now):
                continue
        gone, came = _moved(a, b)
        found.append(_row(path, name, _label(name, left, right), gone, came, a + b))
    first, then = _order(was, now), _order(now, was)
    if first != then:
        gone, came = _moved("\n".join(first), "\n".join(then))
        found.append(_row(path, "", "order", gone, came, "\n".join(then)))
    return found


def _order(units: dict, other: dict) -> list[str]:
    """The statements both sides have, as they stand; where defs stand is nothing."""
    return [
        name
        for name, nodes in units.items()
        if name in other and not isinstance(nodes[0], (*_FUNCTIONS, ast.ClassDef))
    ]


def _settings(name: str, text: str) -> list[str] | None:
    """The pytest and coverage settings a file holds, one line per key."""
    try:
        if name == "pyproject.toml":
            tool = tomllib.loads(text).get("tool", {})
            return _flat({k: tool[k] for k in ("pytest", "coverage") if k in tool})
        if name in ("setup.cfg", "tox.ini"):
            read = configparser.ConfigParser(interpolation=None)
            read.read_string(text)
            return [
                f"{section}.{key} = {value}"
                for section in read.sections()
                if "pytest" in section or "coverage" in section
                for key, value in read[section].items()
            ]
    except (tomllib.TOMLDecodeError, configparser.Error):
        return None
    return None


def _flat(value: object, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        return [x for k, v in value.items() for x in _flat(v, f"{prefix}{k}.")]
    return [f"{prefix.rstrip('.')} = {json.dumps(value, default=str)}"]


def _data_lines(path: str, text: str) -> list[str] | None:
    """The lines that mean something; None when the file cannot be read."""
    name = path.rsplit("/", 1)[-1]
    if "\x00" in text or "\ufffd" in text:
        return None
    if name in ("pyproject.toml", "setup.cfg", "tox.ini"):
        return _settings(name, text)
    try:
        if name.endswith(".json"):
            said = json.loads(text or "{}")
            return json.dumps(said, indent=1, sort_keys=True).splitlines()
        if name.endswith(".toml"):
            tomllib.loads(text)
    except (ValueError, tomllib.TOMLDecodeError):
        return None
    lines = text.splitlines()
    if name.endswith((".toml", ".ini", ".cfg", ".txt", ".coveragerc")):
        lines = [x.strip() for x in lines]
        lines = [x for x in lines if x and not x.startswith(("#", ";"))]
    return lines


def _raw_changes(repo: Path, base: str, head: str) -> list[tuple[str, str, str]]:
    """(status, path, "modes and ids") for every changed path."""
    said = git(repo, "diff", "-z", "--raw", "--no-abbrev", "--no-renames", base, head)
    it = iter(said.split("\0")[:-1])
    return [
        (meta.split()[4], path, meta.lstrip(":").rsplit(" ", 1)[0])
        for meta, path in zip(it, it, strict=True)
    ]


def _file_rows(path: str, status: str, ids: str, before: str, after: str) -> list:
    old_mode, new_mode, old_id, new_id = ids.split()
    unreadable = [
        _row(path, "", "changed, not readable", old_id[:12], new_id[:12], ids)
    ]
    if status == "A" and not _listed_when_new(path):
        return []
    if status == "T" or "160000" in (old_mode, new_mode) or "120000" in ids.split()[:2]:
        return unreadable
    if status == "M" and old_id == new_id:
        return [_row(path, "", "file mode", old_mode, new_mode, ids)]
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".py"):
        rows = expectations_python(path, before, after)
        if rows is None or "\ufffd" in before + after:
            return unreadable
        if status == "D" and not rows:
            return [_row(path, "", "file removed", path, "", ids)]
        if status == "A" and not rows:
            return [_row(path, "", "new file", "", path, new_id)]
        return rows
    was = _data_lines(path, before) if status != "A" else []
    now = _data_lines(path, after) if status != "D" else []
    if was is None or now is None:
        return unreadable
    if was == now and status == "M":
        return []
    gone, came = _moved("\n".join(was), "\n".join(now))
    if not gone and not came and name in SETTINGS:
        return []
    kind = "settings" if name in SETTINGS else "data"
    state = "\n".join(was) + "\0" + "\n".join(now)
    return [_row(path, "", kind, gone, came, state)]


def _assigned(tree: ast.Module) -> dict[str, str]:
    """Module constants and class attributes, by dotted name."""
    return {
        name: _text(nodes)
        for name, nodes in _units(tree).items()
        if isinstance(nodes[-1], ast.Assign | ast.AnnAssign)
        and nodes[-1].value is not None  # a bare annotation states no value
    }


def _app_constants(repo: Path, base: str, head: str, paths: list[str]) -> list[dict]:
    """Changed constants of the application that an existing test reads."""
    before, after = blobs(repo, base, paths), blobs(repo, head, paths)
    changed: list[tuple[str, str, str, str]] = []
    for path in paths:
        old, new = parse(before.get(path, "")), parse(after.get(path, ""))
        if old is None:
            continue
        was, now = _assigned(old), _assigned(new) if new else {}
        changed += [
            (path, name, value, now.get(name, ""))
            for name, value in was.items()
            if now.get(name) != value
        ]
    if not changed:
        return []
    listed = git(repo, "ls-tree", "-r", "-z", "--name-only", base).split("\0")
    tests = [p for p in listed if p.endswith(".py") and test_side(p)]
    readers = []
    for path, source in blobs(repo, base, tests).items():
        tree = parse(source)
        if tree:
            readers.append((imports_of(tree, path), set(WORD.findall(source))))
    found = []
    for path, name, value, now_value in changed:
        leaf, top = name.rsplit(".", 1)[-1], name.split(".")[0]
        modules = set(module_names(path))
        parents = {m.rsplit(".", n)[0] for m in modules for n in (1, 2) if "." in m}
        through = {f"{p}.{top}" for p in parents}
        for imports, words in readers:
            direct = any(
                i == m or i.startswith(f"{m}.") for i in imports for m in modules
            )
            if (direct and (leaf in words or top in words)) or through & imports:
                found.append(
                    _row(path, name, "app constant", value, now_value, now_value)
                )
                break
    return found


def expectations(repo: Path, base: str, head: str) -> list[dict]:
    """Everything that stood for an expectation at `base` and no longer does."""
    changes = _raw_changes(repo, base, head)
    watched = [c for c in changes if expectation_file(c[1])]
    before = blobs(repo, base, [p for s, p, _ in watched if s != "A"])
    after = blobs(repo, head, [p for s, p, _ in watched if s != "D"])
    found: list[dict] = []
    for status, path, ids in watched:
        found += _file_rows(
            path, status, ids, before.get(path, ""), after.get(path, "")
        )
    app = [
        p for s, p, _ in changes
        if s != "A" and p.endswith(".py") and not expectation_file(p)
    ]  # fmt: skip
    return found + _app_constants(repo, base, head, app)


def list_digest(found: list[dict]) -> str:
    """Of file, test, old and new text; no line numbers, no order."""
    rows = sorted(
        json.dumps([x[k] for k in ("file", "test", "kind", "old", "new", "state")])
        for x in found
    )
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16]


# --- searches ----------------------------------------------------------------


class Tree:
    """The text files of the head commit, read once and indexed by word."""

    def __init__(self, repo: Path, commit: str) -> None:
        listed = git(repo, "ls-tree", "-r", "-z", "--name-only", commit)
        self.paths = [p for p in listed.split("\0") if p]
        wanted = [
            p for p in self.paths
            if p.endswith(TEXT_SUFFIXES) and not NOT_PINS.search(p)
        ]  # fmt: skip
        self.source = blobs(repo, commit, wanted)
        self.trees = {p: parse(s) for p, s in self.source.items() if p.endswith(".py")}
        self.tests = sorted(p for p, t in self.trees.items() if t and test_side(p))
        self._tokens: dict[str, set[str]] = {}
        self._words: dict[str, set[str]] = {}

    def tokens(self, path: str) -> set[str]:
        """Words with their dots and slashes: versions, ids, routes, file names."""
        if path not in self._tokens:
            said = TOKEN.findall(self.source[path])
            self._tokens[path] = {t.strip(".:") for t in said} | set(said)
        return self._tokens[path]

    def words(self, path: str) -> set[str]:
        if path not in self._words:
            self._words[path] = set(WORD.findall(self.source[path]))
        return self._words[path]

    def line(self, path: str, value: str) -> int:
        text = self.source[path]
        return text.count("\n", 0, max(text.find(value), 0)) + 1

    def find(self, values: set[str], deadline: Deadline, what: str):
        """(path, line, value) for values that stand whole in a file."""
        if not values:
            return
        whole = {v for v in values if TOKEN.fullmatch(v)}
        rest = values - whole
        for number, path in enumerate(self.source):
            if deadline.passed(what, number, len(self.source)):
                return
            hits = whole & self.tokens(path)
            hits |= {v for v in rest if v in self.source[path]}
            for value in sorted(hits):
                yield path, self.line(path, value), value


class Deadline:
    def __init__(self, seconds: float) -> None:
        self.seconds, self.end = seconds, time.monotonic() + seconds
        self.left_out: dict[str, str] = {}

    def passed(self, section: str, done: int = 0, total: int = 0) -> bool:
        if time.monotonic() < self.end:
            return False
        said = f"after {done} of {total} files" if total else "not started"
        self.left_out.setdefault(section, said)
        return True


def distances(tree: Tree, modules: set[str]) -> dict[str, int]:
    """How many imports away each file is from a changed module."""
    users: dict[str, set[str]] = {}
    for path, parsed in tree.trees.items():
        if parsed:
            for name in imports_of(parsed, path):
                users.setdefault(name, set()).add(path)
    found: dict[str, int] = {}
    wave, step = set(modules), 0
    while wave:
        step += 1
        reached = set().union(*(users.get(name, set()) for name in wave), set())
        reached -= found.keys()
        wave = set()
        for path in reached:
            found[path] = step
            wave.update(module_names(path))
    return found


def _uses(parsed: ast.Module) -> dict[str, int]:
    """Every identifier and string a file names, with its first line."""
    found: dict[str, int] = {}
    for node in ast.walk(parsed):
        said = []
        if isinstance(node, ast.Name):
            said = [node.id]
        elif isinstance(node, ast.Attribute):
            said = [node.attr]
        elif isinstance(node, ast.alias):
            said = [node.name.rsplit(".", 1)[-1]]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if len(node.value) < 200:
                said = node.value.replace("::", ".").split(".")[-1:]
        for name in said:
            found.setdefault(name, getattr(node, "lineno", 1))
    return found


def names_module(tree: Tree, path: str, module: str, owner: str = "") -> bool:
    """The file imports the module or writes its dotted name."""
    modules = set(module_names(module))
    imports = imports_of(tree.trees[path], path)
    if any(i == m or i.startswith(f"{m}.") for i in imports for m in modules):
        return True
    # re-exported by a package above it
    parents = {m.rsplit(".", n)[0] for m in modules for n in (1, 2) if "." in m}
    if owner and {f"{p}.{owner}" for p in parents} & imports:
        return True
    return any("." in m and m in tree.source[path] for m in modules)


def telling(name: str) -> bool:
    """A method name that says something on its own, unlike get or run."""
    return "_" in name.strip("_") or specific(name)


def search(
    tree: Tree, change: Change, also: list[Path], deadline: Deadline
) -> list[dict]:
    found: list[dict] = []
    seen: set[tuple] = set()

    rows: dict[tuple, dict] = {}

    def add(section: str, path: str, line: int, what: str, why: str, **more) -> None:
        key = (section, path, what, why)
        if key not in seen:
            seen.add(key)
            found.append(
                {"section": section, "file": path, "line": line, "what": what,
                 "why": why, **more}
            )  # fmt: skip
            rows[key] = found[-1]
        elif not more.get("weak", True):
            rows[key]["weak"] = False

    def strong(section: str, several: list) -> None:
        for path, what, why in several:
            rows[(section, path, what, why)]["weak"] = False

    add.strong = strong

    away = distances(tree, change.modules)
    named: set[str] = set()
    uses: dict[str, dict[str, int]] = {}
    for number, path in enumerate(tree.tests):
        if deadline.passed("reaches", number, len(tree.tests)):
            break
        uses[path] = _uses(tree.trees[path])
        distance = away.get(path)
        for name in change.names.keys() & uses[path].keys():
            named.add(name)
            # an ordinary word counts only in a file that imports the module
            if distance and (distance == 1 or specific(name)):
                add("reaches", path, uses[path][name], name,
                    f"names it, {distance} import(s) from the change",
                    distance=distance)  # fmt: skip
        if distance == 1:
            add("reaches", path, 1, "module", "imports a changed module", distance=1)
        elif distance:
            add("reaches", path, 1, "module",
                f"imports it through {distance - 1} module(s)",
                distance=distance, far=True)  # fmt: skip
    for path, line, value in tree.find(set(change.text), deadline, "reaches"):
        if test_side(path):
            add("reaches", path, line, value, f"names the {change.text[value]} as text")

    for number, path in enumerate(tree.tests):
        if deadline.passed("fixture, mock, stand-in, parameter", number,
                           len(tree.tests)):  # fmt: skip
            break
        #: names this file replaces, by the module that defines them
        mocked: dict[str, dict[str, list]] = {}
        for node in ast.walk(tree.trees[path]):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if _is_fixture(node):
                    for name in change.names.keys() & _uses(node).keys():
                        add("fixture", path, node.lineno, node.name, f"makes {name}")
            elif isinstance(node, ast.Call):
                _call(node, path, tree, change, add, mocked)
            elif isinstance(node, ast.ClassDef):
                _stand_in_class(node, path, change, add)

    for path, line, value in tree.find(change.old_values, deadline, "pinned"):
        add("pinned", path, line, value, "the old value is still written")
    _siblings(tree, change, deadline, add)

    if not deadline.passed("no-test"):
        for name, path in sorted(change.names.items()):
            if name not in named and not any(name in used for used in uses.values()):
                add("no-test", path, 1, name, "no test file names it")

    for other in also:
        wanted = {
            m for m in change.modules if "." in m and not m.startswith("packages.")
        }
        if not wanted or deadline.passed("dependant"):
            continue
        there = Tree(other, git(other, "rev-parse", "HEAD").strip())
        for path, line, value in there.find(wanted, deadline, "dependant"):
            add("dependant", f"{other.name}/{path}", line, value,
                "names a changed module")  # fmt: skip
    return found


def _siblings(tree: Tree, change: Change, deadline: Deadline, add) -> None:
    """Test files that list what stood beside a new member, and not the new one."""
    families = [
        (fresh, siblings)
        for fresh, had in change.grown
        if len(siblings := {x for x in had if specific(x) and WORD.fullmatch(x)}) >= 3
    ]
    if not families:
        return
    files = [p for p in tree.source if test_side(p)]
    for number, path in enumerate(files):
        if deadline.passed("pinned", number, len(files)):
            return
        words = tree.words(path)
        for fresh, siblings in families:
            matched = siblings & words
            if len(matched) < max(3, len(siblings) // 2):
                continue
            for value in sorted(fresh - words):
                add("pinned", path, min(tree.line(path, m) for m in matched), value,
                    f"lists {len(matched)} of its siblings, "
                    "not this new one")  # fmt: skip


def _call(
    node: ast.Call, path: str, tree: Tree, change: Change, add, mocked: dict
) -> None:
    called = getattr(node.func, "attr", getattr(node.func, "id", ""))
    keywords = {k.arg for k in node.keywords if k.arg}
    if called in ("patch", "setattr", "object", "delattr"):
        texts = [
            a.value
            for a in node.args
            if isinstance(a, ast.Constant) and isinstance(a.value, str)
        ]
        for text in texts:
            last = text.rsplit(".", 1)[-1]
            if last in change.names and (
                called != "object" or "patch" in ast.unparse(node.func)
            ):
                module = change.names[last]
                seen = mocked.setdefault(module, {})
                weak = not (telling(last) or names_module(tree, path, module))
                add("mock", path, node.lineno, text, f"replaces {last}", weak=weak)
                seen.setdefault(last, []).append((path, text, f"replaces {last}"))
                if len(seen) >= 2:
                    add.strong("mock", [row for rows in seen.values() for row in rows])
    gone = change.removed_parameters.get(called, set()) & keywords
    for name in sorted(gone):
        add("parameter", path, node.lineno, f"{called}({name}=)",
            "the parameter is gone or renamed")  # fmt: skip
    if called == "SimpleNamespace" and keywords:
        for owner, methods in change.classes.items():
            if keywords <= methods:
                module, name = owner.split("::")
                weak = not (
                    len(keywords) >= 2
                    or any(telling(k) for k in keywords)
                    or names_module(tree, path, module, name.split(".")[0])
                )
                lacks = sorted(m for m in methods - keywords if not m.startswith("_"))
                add("stand-in", path, node.lineno,
                    f"SimpleNamespace({', '.join(sorted(keywords))})",
                    f"imitates {owner}"
                    + (f"; lacks {', '.join(lacks[:8])}" if lacks else ""),
                    weak=weak)  # fmt: skip


def _stand_in_class(node: ast.ClassDef, path: str, change: Change, add) -> None:
    mine = members(node)
    if not mine or node.name.startswith("Test"):
        return
    for owner, methods in change.classes.items():
        name = owner.rsplit("::", 1)[1]
        shared = {m for m in mine & methods if not m.startswith("_")}
        same = node.name.lstrip("_").removeprefix("Fake") == name.lstrip("_")
        if shared and (same or (len(shared) >= 2 and len(shared) * 2 >= len(mine))):
            add("stand-in", path, node.lineno, f"class {node.name}",
                f"imitates {owner}: {', '.join(sorted(shared)[:8])}")  # fmt: skip


# --- input and output --------------------------------------------------------


def from_range(repo: Path, base: str, head: str) -> Change:
    change = Change()
    paths = [(s, p) for s, p in changed_paths(repo, base, head) if not test_side(p)]
    python = [p for _, p in paths if p.endswith(".py")]
    before = blobs(repo, base, python)
    after = blobs(repo, head, python)
    for _, path in paths:
        change.files.append(path)
        if path.endswith(".py"):
            change.python(path, before.get(path, ""), after.get(path, ""))
        elif path.endswith(TEXT_SUFFIXES) and not NOT_PINS.search(path):
            change.other(path, *diff_lines(repo, base, head, path))
    return change


def from_plan(repo: Path, head: str, plan: list[str]) -> Change:
    change = Change()
    for item in plan:
        kind, colon, value = item.partition(":")
        if colon and kind in ("table", "route", "template"):
            change.text[value] = kind
        elif colon and kind == "value":
            change.old_values.add(value)
        else:
            path, _, name = item.partition("::")
            source = git(repo, "show", f"{head}:{path}")
            change.files.append(path)
            names = [name] if name else list(definitions(parse(source)))
            for each in names:
                if each not in definitions(parse(source)):
                    raise ValueError(f"{path} has no {each}")
                change.python(path, source, source, only=each)
    return change


def lines(result: dict, every: bool = False, weak: bool = False) -> list[str]:
    said = []
    for section in SECTIONS:
        if section == "expectation" and result["digest"] is None:
            continue
        cut = [v for k, v in result["left_out"].items() if section in k]
        rows = [x for x in result["findings"] if x["section"] == section]
        hidden = [x for x in rows if x.get("weak") and not weak]
        rows = [x for x in rows if x not in hidden]
        shown = [x for x in rows if every or not x.get("far")]
        shown.sort(key=lambda x: x.get("distance", 1))
        # what a reader signs is printed whole; long search results are not
        if section == "expectation":
            said += _by_file(rows)
            continue
        if not every:
            shown = shown[:SHOWN]
        more = len(rows) - len(shown)
        note = f" (and {more} more in the JSON)" if more else ""
        total = len(shown) if rows else "nothing found by these searches"
        if cut:
            total = f"{len(shown)} found, NOT SEARCHED to the end ({cut[0]})"
        if hidden:
            note += f" ({len(hidden)} weaker matches not shown; --weak shows them)"
            total = total if rows or cut else 0
        said.append(f"## {section}: {total}{note}")
        for x in shown:
            where = f"{x['file']}:{x['line']}" if "line" in x else x["file"]
            row = f"{section}\t{where}\t{x['what']}\t{x['why']}"
            said.append(row[:400])
    if result["digest"] is not None:
        said.append(f"list:{result['digest']}")
    said.append(BLIND)
    return said


def _by_file(rows: list[dict]) -> list[str]:
    """What a reader signs: every change, one line, under its file."""

    def short(text: str) -> str:
        return text if len(text) <= 160 else f"{text[:160]} [cut; whole in --json]"

    said = [f"## expectation: {len(rows) or 'nothing found by these searches'}"]
    at = None
    for x in sorted(rows, key=lambda x: x["file"]):
        if x["file"] != at:
            at = x["file"]
            said.append(f"### {at}")
        old, new = short(x["old"] or "-"), short(x["new"] or "-")
        said.append(f"expectation\t{x['what']}\t{old} => {new}")
    return said


def impact(
    repo: Path,
    head: str,
    base: str | None = None,
    plan: list[str] | None = None,
    also: list[Path] | None = None,
    seconds: float = 55,
) -> dict:
    deadline = Deadline(seconds)
    head = git(repo, "rev-parse", "--verify", f"{head}^{{commit}}").strip()
    if base:
        base = git(repo, "rev-parse", "--verify", f"{base}^{{commit}}").strip()
        change = from_range(repo, base, head)
        changed = expectations(repo, base, head)
    else:
        change, changed = from_plan(repo, head, plan or []), None
    findings = [
        {"section": "expectation", "file": x["file"],
         "what": f"{x['test'] or x['file']} [{x['kind']}]",
         "why": f"old: {x['old'] or '-'} => new: {x['new'] or '-'}",
         "old": x["old"], "new": x["new"]}
        for x in changed or []
    ]  # fmt: skip
    # the list of changed expectations above is never cut: it is what is signed
    findings += search(Tree(repo, head), change, also or [], deadline)
    return {
        "base": base,
        "head": head,
        "digest": None if changed is None else list_digest(changed),
        "expectations": len(changed or []),
        "findings": findings,
        "left_out": deadline.left_out,
    }


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--base")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--plan", nargs="+")
    parser.add_argument("--also", type=Path, action="append", default=[])
    parser.add_argument("--json", type=Path)
    parser.add_argument(
        "--weak", action="store_true",
        help="also show look-alikes tied to the change by a short name alone",
    )  # fmt: skip
    parser.add_argument("--seconds", type=float, default=55)
    args = parser.parse_args(arguments)
    if bool(args.base) == bool(args.plan):
        parser.error("give either --base (with --head) or --plan")
    try:
        result = impact(
            args.repo, args.head, args.base, args.plan, args.also, args.seconds
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"cannot read: {exc}", file=sys.stderr)
        return 2
    if args.json:
        args.json.write_text(json.dumps(result, indent=1))
    print("\n".join(lines(result, weak=args.weak)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
