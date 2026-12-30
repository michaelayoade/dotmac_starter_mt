"""A changed default without its line (D-1667).

``docs/setting_defaults.json`` holds each declared default as last released: per
setting, feature flag and kind of record in the recycle bin. A default that
differs needs ``default_changed(...)`` in a migration step, or a step of its own
named in the register (``"own_step": {"step": ..., "new": ...}``). Of a secret
only whether there is a default is held.

    python scripts/setting_defaults.py                 check
    python scripts/setting_defaults.py --write         add new, take gone out
    python scripts/setting_defaults.py --released TEXT at a release

Stands on the application's own imports: run it with the sources on the path,
as for the start check.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import inspect
import json
import os
import pkgutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
FILE: Final = ROOT / "docs" / "setting_defaults.json"
SECTIONS: Final = ("settings", "flags", "kinds")


@dataclass(frozen=True)
class Call:
    step: str
    name: str
    old: object
    new: object
    existing: str


def calls_in(source: str, path: str) -> list[Call]:
    """The ``default_changed`` calls of one step; the values written out."""
    tree = ast.parse(source, path)
    step = next(
        (
            node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(getattr(t, "id", "") == "revision" for t in node.targets)
            and isinstance(node.value, ast.Constant)
        ),
        Path(path).stem,
    )
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = getattr(node.func, "id", getattr(node.func, "attr", ""))
        if called != "default_changed":
            continue
        said = {k.arg: k.value for k in node.keywords}
        args = list(node.args) + [said.get(n) for n in ("domain", "key", "old", "new")]
        try:
            domain, key, old, new = (ast.literal_eval(a) for a in args[:4])
            existing = ast.literal_eval(said["existing"])
        except (KeyError, ValueError, TypeError):
            raise SystemExit(
                f"{path}: write domain, key, old, new and existing out as values"
            ) from None
        found.append(Call(str(step), f"{domain}/{key}", old, new, existing))
    return found


def calls(root: Path = ROOT) -> list[Call]:
    found = []
    steps = [
        *root.glob("alembic/versions/*.py"),
        *root.glob("packages/*/src/*/migrations/versions/*.py"),
    ]
    for path in sorted(steps):
        source = path.read_text(encoding="utf-8")
        if "default_changed" in source:
            found += calls_in(source, str(path))
    return found


def _plain(value: object) -> Any:
    if isinstance(value, str):
        return str(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, set | frozenset):
        return sorted(_plain(v) for v in value)
    return str(value)


def _modules() -> list[str]:
    """Every module of every package and of the applications. Left out: the
    steps, and the ``main`` modules, which compose an application: declarations
    stand in what they import."""
    tops = sorted(
        {
            p.parent
            for pattern in ("packages/*/src/*/__init__.py", "app/__init__.py")
            for p in ROOT.glob(pattern)
        }
    )
    names = []
    for top in tops:
        sys.path.insert(0, str(top.parent))
        names.append(top.name)
        names += [
            m.name
            for m in pkgutil.walk_packages([str(top)], f"{top.name}.")
            if ".migrations" not in m.name
            and not m.name.endswith((".main", "__main__"))
        ]
    return names


#: A module that names one of these has to import, or the check stops.
_DECLARES: Final = (
    "SettingSpec",
    "register_specs",
    "FeatureFlagSpec",
    "RecordTypeSpec",
)


def _import(name: str) -> Any:
    """``name`` imported; None where only an outside library is not installed
    and its whole package declares nothing."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if (exc.name or "").startswith(("dotmac", "app.", "scripts")):
            raise
        top = name.split(".")[0]
        sources = [
            path.read_text(encoding="utf-8")
            for path in ROOT.glob(f"packages/*/src/{top}/**/*.py")
        ]
        if not sources or any(w in text for text in sources for w in _DECLARES):
            raise
        print(f"not loaded, declares nothing: {name} (needs {exc.name})")
        return None


def _register_books_settings(loaded: list[Any]) -> None:
    """The books' posting settings per owner are declared at composing: ask what
    the loaded modules give to the books for who the owners are."""
    from dotmac_accounting.manifest import BOOKS_POINT
    from dotmac_accounting.posting_settings import register_posting_settings
    from dotmac_kernel.modules import ModuleManifest

    register_posting_settings(
        {
            contribution.entry.target()["owner"]
            for module in loaded
            for value in list(vars(module).values())
            if isinstance(value, ModuleManifest)
            for contribution in value.contributions
            if contribution.point == BOOKS_POINT
        }
    )


def declared() -> dict[str, dict[str, dict[str, Any]]]:
    """What the code declares now. A module that doesn't import stops the check."""
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@127.0.0.1:1/x")
    os.environ.setdefault("TRUSTED_PROXY_NETWORKS", "192.0.2.1/32")
    sys.path.insert(0, str(ROOT))
    from scripts.relationship_register import _stand_in_compiled_parts

    _stand_in_compiled_parts()
    from dotmac_kernel.module_choice import assume_released_when_unread

    assume_released_when_unread()  # no database here
    loaded = [m for name in _modules() if (m := _import(name)) is not None]

    _register_books_settings(loaded)

    from dotmac_kernel.flags import FeatureFlagSpec
    from dotmac_kernel.recycle_bin import RecordTypeSpec
    from dotmac_kernel.settings_resolver import all_specs

    now: dict[str, dict[str, dict[str, Any]]] = {s: {} for s in SECTIONS}
    for spec in all_specs():
        entry: dict[str, Any] = (
            {"secret": True, "default": spec.default not in (None, "")}
            if spec.is_secret
            else {"default": _plain(spec.default)}
        )
        if not spec.inherits:
            entry["inherits"] = False
        now["settings"][f"{spec.domain}/{spec.key}"] = entry

    def look(value: object) -> None:
        if isinstance(value, FeatureFlagSpec):
            now["flags"][value.code] = {"default": _plain(value.default)}
        elif isinstance(value, RecordTypeSpec):
            now["kinds"][value.code] = {"default": value.default_days}
        elif isinstance(value, list | tuple):
            for one in value:
                look(one)
        else:
            for part in ("feature_flags", "record_types"):
                held = getattr(value, part, None)
                if isinstance(held, list | tuple):
                    look(held)

    for module in loaded:
        for value in list(vars(module).values()):
            # a kind of record is made by a function that takes nothing
            if getattr(value, "__annotations__", {}).get("return") in (
                "RecordTypeSpec",
                RecordTypeSpec,
            ) and not isinstance(value, type):
                needed = inspect.signature(value).parameters.values()
                if all(p.default is not p.empty for p in needed):
                    value = value()
            if not isinstance(value, type):
                look(value)
    made = sum(
        path.read_text(encoding="utf-8").count("return RecordTypeSpec(")
        for path in ROOT.glob("packages/*/src/**/*.py")
    )
    if len(now["kinds"]) < made:
        raise SystemExit(
            f"{made} kinds of record are declared and {len(now['kinds'])} found"
        )
    return now


def _same(a: object, b: object) -> bool:
    return type(a) is type(b) and a == b


def refusals(
    register: dict[str, Any], now: dict[str, Any], said: list[Call]
) -> list[str]:
    out = []
    released_calls = set(register.get("released_calls", []))
    open_calls: dict[str, list[Call]] = {}
    for call in sorted(said, key=lambda c: c.step):
        if call.step not in released_calls:
            open_calls.setdefault(call.name, []).append(call)
    for name, chain in sorted(open_calls.items()):
        entry = now["settings"].get(name, {})
        if entry.get("secret"):
            out.append(f"{name} is a secret: it takes no default_changed")
        if entry.get("inherits") is False and any(c.existing == "keeps" for c in chain):
            out.append(
                f"{name} does not inherit, so a platform row is never read: "
                '"keeps" needs a step of its own'
            )
    for section in SECTIONS:
        for name, held in sorted(register[section].items()):
            if name not in now[section]:
                continue
            released, current = held["default"], _plain(now[section][name]["default"])
            chain = open_calls.get(name, []) if section == "settings" else []
            own = held.get("own_step")
            if own:
                if _same(released, current):
                    out.append(f"{name}: step {own['step']} has no changed default")
                elif not _same(own["new"], current):
                    out.append(
                        f"{name}: the register says step {own['step']} brings "
                        f"{own['new']!r}, the code has {current!r}"
                    )
            elif chain:
                value = released
                for call in chain:
                    if not _same(_plain(call.old), value):
                        out.append(
                            f"{name}: step {call.step} says the old default is "
                            f"{call.old!r}, it was {value!r}"
                        )
                    value = _plain(call.new)
                if not _same(value, current):
                    out.append(
                        f"{name}: the steps end at {value!r}, the code has {current!r}"
                    )
            elif not _same(released, current):
                out.append(
                    f"{name}: the default changed from {released!r} to {current!r} "
                    "without default_changed or a step of its own"
                )
    return out


def written(register: dict[str, Any], now: dict[str, Any]) -> dict[str, Any]:
    """New entries added, gone ones taken out; what is held stays as released."""
    out = dict(register)
    for section in SECTIONS:
        held = register.get(section, {})
        out[section] = {
            name: held.get(name, {k: v for k, v in entry.items() if k != "inherits"})
            for name, entry in now[section].items()
        }
    return out


def released(
    register: dict[str, Any], now: dict[str, Any], said: list[Call], what: str
) -> dict[str, Any]:
    out = written({"made_from": what}, now)
    out["released_calls"] = sorted({call.step for call in said})
    return out


def render(register: dict[str, Any]) -> str:
    return json.dumps(register, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--write", action="store_true")
    how.add_argument("--released", metavar="TEXT", help="what was released")
    how.add_argument("--first", metavar="TEXT", help="make the register once")
    args = parser.parse_args(argv)

    now, said = declared(), calls()
    if args.first:
        if FILE.exists():
            print(f"{FILE.name} is there: it is never made again over itself")
            return 1
        FILE.write_text(render(released({}, now, said, args.first)), encoding="utf-8")
        print(f"wrote {FILE}: {len(now['settings'])} settings")
        return 0
    register = json.loads(FILE.read_text(encoding="utf-8"))
    found = refusals(register, now, said)
    for line in found:
        print(line)
    if found:
        return 1
    if args.write:
        FILE.write_text(render(written(register, now)), encoding="utf-8")
        print(f"wrote {FILE}")
    elif args.released:
        FILE.write_text(
            render(released(register, now, said, args.released)), encoding="utf-8"
        )
        print(f"wrote {FILE}")
    else:
        for section in SECTIONS:
            new = len(set(now[section]) - set(register[section]))
            gone = len(set(register[section]) - set(now[section]))
            print(f"{section}: {len(now[section])}, new {new}, gone {gone}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
