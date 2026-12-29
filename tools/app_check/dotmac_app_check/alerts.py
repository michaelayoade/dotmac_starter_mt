"""Readiness and alert rules: the two things that look healthy while blind."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from dotmac_app_check.checks import Finding, _call, _constant
from dotmac_app_check.source import App

_ALERT = re.compile(r"^\s*-\s*alert:\s*(\S+)")
_EXPRESSION = re.compile(r"^(\s*)expr:\s*(.*)$")
#: An upper comparison with a plain number: what fires a time alert.
_ABOVE = re.compile(r">(=?)\s*(?:bool\s+)?(\d+(?:\.\d+)?)(?![\d\w.])")
_TASK = re.compile(r'\btask\s*(=~|=)\s*\\?"((?:[^"\\]|\\.)*?)\\?"')


def _settings_text(app: App, rules: dict) -> str:
    """The environment files without what is commented out."""
    lines = []
    for name in rules["start"]["environment_files"]:
        for line in app.read(name).split("\n"):
            if not line.lstrip().startswith("#"):
                lines.append(re.sub(r"\s#.*$", "", line))
    return "\n".join(lines)


def _is_on(value: str, kind: str) -> bool:
    value = value.strip().strip("\"'")
    if found := re.fullmatch(r"\$\{\w+(?::?-(.*))?\}", value):
        value = (found[1] or "").strip("\"'")
    if kind == "flag":
        return value.lower() in ("1", "true", "yes", "on")
    return bool(value)


def switched_on(app: App, rules: dict) -> Iterator[Finding]:
    """What stays off until reviewed: error reports and tracing."""
    text = _settings_text(app, rules)
    for item in rules["health"]["off_until_reviewed"]:
        written = re.findall(rf"\b{item['setting']}[ \t]*[=:][ \t]*([^\n]*)", text)
        in_code = any(
            keyword.arg == item["argument"]
            and not (
                isinstance(keyword.value, ast.Constant)
                and keyword.value.value in (None, False, "")
            )
            for module in app.python
            if module.tree
            for node in ast.walk(module.tree)
            if isinstance(node, ast.Call) and _call(node) == "MonitoringSettings"
            for keyword in node.keywords
        )
        if in_code or any(_is_on(value, item["kind"]) for value in written):
            yield Finding("health", item["code"], "application")


def table_check(app: App, rules: dict, started: bool) -> Iterator[Finding]:
    """An app not built by the starter has no readiness check of its tables unless
    it registers one and names it as required: without both, `ready` passes on an
    empty database."""
    if started:
        return
    calls = set(rules["health"]["table_check_calls"])
    text = _settings_text(app, rules)
    setting = rules["health"]["required_setting"]
    required = {
        item.strip()
        for found in re.findall(rf"\b{setting}\s*[=:]\s*[\"']?([\w.,\- ]+)", text)
        for item in found.split(",")
    }
    for module in app.python:
        for node in ast.walk(module.tree) if module.tree else ():
            if (
                isinstance(node, ast.Call)
                and _call(node) == "register_check"
                and len(node.args) > 1
                and isinstance(node.args[1], ast.Call)
                and _call(node.args[1]) in calls
                and _constant(node.args[0]) in required
            ):
                return
    yield Finding("health", "no-table-check", "application")


def _yaml_expressions(text: str) -> Iterator[tuple[str, str]]:
    lines = text.split("\n")
    name = "?"
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if found := _ALERT.match(line):
            name = found[1].strip("\"'")
        if not (found := _EXPRESSION.match(line)):
            continue
        parts = [found[2]]
        indent = len(found[1])
        while index < len(lines) and (
            not lines[index].strip()
            or len(lines[index]) - len(lines[index].lstrip()) > indent
        ):
            parts.append(lines[index])
            index += 1
        yield name, " ".join(p.strip() for p in parts if p.strip() not in ("|", ">"))


def _toml_expressions(value: object, name: str = "?") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        name = str(value.get("code") or value.get("name") or name)
        for key, item in value.items():
            if key in ("expr", "expression") and isinstance(item, str):
                yield name, item
            else:
                yield from _toml_expressions(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _toml_expressions(item, name)


def expressions(app: App, rules: dict) -> Iterator[tuple[str, str]]:
    skip = set(rules["skip_dirs"])
    seen: set[str] = set()
    for pattern in rules["alerts"]["files"]:
        for path in sorted(app.root.glob(pattern)):
            relative = path.relative_to(app.root)
            key = relative.as_posix()
            if not path.is_file() or key in seen or set(relative.parts) & skip:
                continue
            seen.add(key)
            if path.suffix == ".toml":
                yield from _toml_expressions(app._toml(key))
            else:
                yield from _yaml_expressions(app.read(key))


def task_names(app: App, rules: dict) -> set[str]:
    """The names Celery records: the given one, else module path and function."""
    decorators = set(rules["alerts"]["task_decorators"])
    names = set()
    for module in app.python:
        dotted = module.path.removesuffix(".py").removeprefix("src/")
        dotted = dotted.replace("/", ".").removesuffix(".__init__")
        for node in ast.walk(module.tree) if module.tree else ():
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for mark in node.decorator_list:
                call = mark if isinstance(mark, ast.Call) else None
                target = call.func if call else mark
                last = ast.unparse(target).rsplit(".", 1)[-1]
                if last not in decorators:
                    continue
                given = next(
                    (
                        _constant(k.value)
                        for k in (call.keywords if call else [])
                        if k.arg == "name"
                    ),
                    None,
                )
                names.add(given or f"{dotted}.{node.name}")
    return names


def _largest(app: App, rules: dict, histogram: dict) -> float:
    """The largest bucket: the app's stated setting, else the starter's default."""
    setting = histogram.get("setting")
    if setting:
        text = _settings_text(app, rules)
        found = re.search(rf"\b{setting}\s*[=:]\s*[\"']?([\d.,]+)", text)
        if found:
            return max(float(x) for x in found[1].split(",") if x)
    return float(histogram["largest"])


def alerts(app: App, rules: dict) -> Iterator[Finding]:
    names = None
    reported: set[tuple[str, str, str]] = set()
    for alert, expression in expressions(app, rules):
        if "histogram_quantile" in expression:
            for histogram in rules["alerts"]["histogram"]:
                metric = histogram["metric"]
                if f"{metric}_bucket" not in expression:
                    continue
                largest = _largest(app, rules, histogram)
                for equal, number in _ABOVE.findall(expression):
                    value = float(number)
                    if value > largest or (value == largest and not equal):
                        key = ("time-above-buckets", alert, "")
                        if key not in reported:
                            reported.add(key)
                            yield Finding(
                                "alerts",
                                key[0],
                                alert,
                                detail=f"{number}s; {metric} ends at {largest:g}s",
                            )
        if not any(m in expression for m in rules["alerts"]["job_metrics"]):
            continue
        for operator, written in _TASK.findall(expression):
            wanted = written.replace("\\\\", "\\")
            names = task_names(app, rules) if names is None else names
            if operator == "=":
                known = wanted in names
            else:
                try:
                    known = any(re.fullmatch(wanted, n) for n in names)
                except re.error:
                    known = False
            key = ("job-not-recorded", alert, wanted)
            if not known and key not in reported:
                reported.add(key)
                yield Finding("alerts", key[0], f"{alert}:{wanted}")
