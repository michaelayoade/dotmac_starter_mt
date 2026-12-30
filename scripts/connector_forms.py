"""Every installed connector can be set up from the connection page.

    python scripts/connector_forms.py [root]

For each connector of this tree and each of its capabilities, a filled-in
example of the required settings goes through what saving asks before it writes:
the form's fields, the needed settings, the address range, the rule for secrets,
the settings' schema and the declared ceiling. One that cannot be saved, and one
with nothing to test it by and no reason said, is a finding. No database, no
network, nothing of a provider is called. A connector whose outside library is
not installed here is listed as not judged.
"""

from __future__ import annotations

import importlib
import re
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

GROUP = "dotmac_integration.connectors"
ALLOWED_RANGE = "192.0.2.0/24"
#: Tried in turn until one fits the setting's pattern and length.
_WORDS = (
    "made-up",
    "https://example.test/v1",
    "192.0.2.10",
    "example.test",
    "NGN",
    "01-01-2026",
    "2026-01-01T00:00:00Z",
    "ops@example.test",
    "123456789012",
    "1",
    "abc",
    "ABC",
    "NG",
)


def plugins(root: Path) -> tuple[list[Any], list[str]]:
    """The connectors of the tree at ``root``, by the entry points it declares,
    and those that need a library this interpreter does not have."""
    for source in sorted((root / "packages").glob("*/src")):
        if str(source) not in sys.path:
            sys.path.insert(0, str(source))
    found: list[Any] = []
    unjudged: list[str] = []
    for project in sorted((root / "packages").glob("*/pyproject.toml")):
        declared = tomllib.loads(project.read_text(encoding="utf-8"))
        entries = declared.get("tool", {}).get("poetry", {}).get("plugins", {})
        entries = entries or declared.get("project", {}).get("entry-points", {})
        for key, target in entries.get(GROUP, {}).items():
            module, _, name = target.partition(":")
            try:
                found.append(getattr(importlib.import_module(module), name))
            except ModuleNotFoundError as exc:
                if str(exc.name).startswith("dotmac"):
                    raise
                unjudged.append(f"{key}: needs {exc.name}, not installed here")
    return found, unjudged


def _made(tokens: Any) -> str:
    """The shortest plain text of a parsed pattern (no look-arounds)."""
    out = ""
    for op, arg in tokens:
        kind = str(op)
        if kind == "LITERAL":
            out += chr(arg)
        elif kind in ("MAX_REPEAT", "MIN_REPEAT"):
            out += _made(arg[2]) * arg[0]
        elif kind == "SUBPATTERN":
            out += _made(arg[3])
        elif kind == "BRANCH":
            out += _made(arg[1][0])
        elif kind == "ANY":
            out += "a"
        elif kind in ("IN", "NOT_LITERAL"):
            one = re.compile(_class(kind, arg))
            out += next((c for c in "1a0A-_./:+" if one.fullmatch(c)), "a")
    return out


def _class(kind: str, arg: Any) -> str:
    """One character class of a parsed pattern, written again."""
    if kind == "NOT_LITERAL":
        return f"[^{re.escape(chr(arg))}]"
    known = {"CATEGORY_DIGIT": "\\d", "CATEGORY_WORD": "\\w", "CATEGORY_SPACE": "\\s"}
    parts = []
    for op, value in arg:
        name = str(op)
        if name == "NEGATE":
            parts.append("^")
        elif name == "LITERAL":
            parts.append(re.escape(chr(value)))
        elif name == "RANGE":
            parts.append("-".join(re.escape(chr(end)) for end in value))
        elif name == "CATEGORY":
            word = str(value)
            parts.append(
                known.get(word, known.get(word.replace("_NOT", ""), "").upper())
            )
    return f"[{''.join(parts)}]"


def _word(rule: Mapping[str, Any], name: str) -> str:
    if name == "address" and "pattern" not in rule:
        return "192.0.2.10"
    pattern = rule.get("pattern")
    made = [_made(re._parser.parse(pattern))] if pattern else []
    for word in (*_WORDS, *made):
        if pattern and not re.search(pattern, word):
            continue
        if rule.get("minLength", 0) <= len(word) <= rule.get("maxLength", len(word)):
            return word
    return _WORDS[0]


def example(plugin: Any, capability: Any) -> dict[str, str]:
    """The form of one capability, filled in: what it requires, and the port
    where a range is asked."""
    from dotmac_integration import connections

    manifest = plugin.manifest
    needed = set((capability.config_schema or {}).get("required", ()))
    spans = manifest.fleet_port_ranges
    given: dict[str, str] = {}
    for item in connections.fields_of(manifest):
        port = item.name == "port" and bool(spans)
        if item.name not in needed and not port:
            continue
        rule = item.rule
        if item.kind in ("boolean", "fixed"):
            continue
        if "enum" in rule:
            given[item.name] = str(rule["enum"][0])
        elif item.kind == "number":
            value = spans[0].first_port if port else rule.get("minimum", 1)
            given[item.name] = str(rule.get("default", value))
        else:
            words = rule.get("items") if item.kind == "long" else rule
            given[item.name] = _word(words or {}, item.name)
    return given


def _testable(plugin: Any) -> bool:
    """Something to test it by, a reason why not, or a use that says it."""
    from dotmac_integration.spi import ConnectorMode

    named = (
        "test_question",
        "test_poll",
        "validate_asks",
        "untested_because",
        "check_capabilities",
        "payment_capabilities",
        "report_list",
        "message_channels",
    )
    # a list or a call is taken by a module of the application that composes it
    taken = {ConnectorMode.PROVISION, ConnectorMode.POLL, ConnectorMode.INGRESS}
    return any(getattr(plugin, name, None) for name in named) or bool(
        taken & set(getattr(plugin, "modes", ()))
    )


def faults(plugin: Any) -> list[str]:
    from dotmac_integration import connections, lifecycle
    from dotmac_integration.secret_refs import validate_config_revision
    from dotmac_integration.spi import validate_network_targets

    manifest = plugin.manifest
    found: list[str] = []
    for capability in manifest.capabilities:
        where = capability.capability_id
        config, errors = connections._config(manifest, example(plugin, capability))
        found += [f"{where}: {name}: {words}" for name, words in errors.items()]
        ready = connections.usable(manifest, config)
        if where not in ready:
            missing = set((capability.config_schema or {}).get("required", ()))
            found.append(f"{where}: not on the form: {sorted(missing - set(config))}")
        targets: tuple[Any, ...] = ()
        if manifest.fleet_port_ranges:
            targets, wrong = connections.range_targets(plugin, config, ALLOWED_RANGE)
            if wrong:
                found.append(f"{where}: allowed range: {wrong}")
        refs = {binding.name: binding.name for binding in manifest.secrets_asked}
        try:
            validate_config_revision(config, dict(refs))
            validate_network_targets(manifest.fleet_targets, targets)
        except ValueError as exc:  # both refusals carry names, never a value
            found.append(f"{where}: {exc}")
        found += [
            f"{where}: {code}"
            for code in lifecycle._schema_error_codes(manifest, set(ready), config)
        ]
    if not _testable(plugin):
        found.append("nothing to test it by, and no reason said")
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    every, unjudged = plugins(root)
    lines = [
        f"{plugin.manifest.connector_key}: {fault}"
        for plugin in every
        for fault in faults(plugin)
    ]
    for line in sorted(set(lines)):
        print(line)
    for line in unjudged:
        print(f"not judged: {line}")
    print(
        f"connector_forms: {len(every)} connectors, {len(set(lines))} findings, "
        f"{len(unjudged)} not judged"
    )
    return 1 if lines or not every else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
