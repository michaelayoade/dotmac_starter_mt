"""Write the standard the app check compares against, from this repository.

python -m tools.build_app_standard          # rewrite
python -m tools.build_app_standard --check  # refuse drift
"""

from __future__ import annotations

import ast
import importlib
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "tools/app_check/dotmac_app_check/standard.json"
BUILDING_BLOCKS = ("alembic", "fastapi", "pydantic", "sqlalchemy", "starlette")
LOGINS = [
    "app_admin",
    "app_user",
    "outbox_dispatcher",
    "platform_api",
    "platform_outbox_dispatcher",
]


_MONEY = re.compile(r"""keeps_money["']?\s*[:=]\s*True|money_tables["']?\s*[:=]""")


def _distributions() -> dict:
    found: dict[str, dict] = {}
    for path in sorted(ROOT.glob("packages/*/pyproject.toml")):
        project = tomllib.loads(path.read_text("utf-8"))["tool"]["poetry"]
        manifest = next(path.parent.glob("src/*/manifest.py"), None)
        said = manifest.read_text("utf-8") if manifest else ""
        found[project["name"]] = {
            "version": project["version"],
            "needs": sorted(
                n
                for n, spec in project["dependencies"].items()
                if n.startswith("dotmac-")
                and not (isinstance(spec, dict) and spec.get("optional"))
            ),
        }
        # A money module that does not say what of it is open can't be taken off.
        if _MONEY.search(said) and "still_open" not in said:
            found[project["name"]]["open_work_unsaid"] = True
    return found


def _kernel_tables() -> set[str]:
    from dotmac_kernel.models import Base

    # Only the files that declare a table: others open connections on import.
    kernel = ROOT / "packages/dotmac-kernel/src/dotmac_kernel"
    for path in sorted(kernel.rglob("*.py")):
        relative = path.relative_to(kernel)
        if relative.parts[0] not in ("migrations", "testing") and (
            "__tablename__" in path.read_text("utf-8")
        ):
            name = ".".join(relative.with_suffix("").parts)
            importlib.import_module(f"dotmac_kernel.{name}")
    return {t.name for t in Base.metadata.tables.values() if t.schema is None}


def _environment() -> list[str]:
    source = (ROOT / "packages/dotmac-kernel/src/dotmac_kernel/config.py").read_text(
        "utf-8"
    )
    names = {
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", node.value)
    }
    example = ROOT / ".env.example"
    if example.is_file():
        names.update(
            re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", example.read_text("utf-8"), re.M)
        )
    return sorted(names)


def build() -> dict:
    distributions = _distributions()
    lock = tomllib.loads((ROOT / "poetry.lock").read_text("utf-8"))
    locked = {p["name"].lower(): p["version"] for p in lock["package"]}
    python = re.search(
        r"^FROM\s+\S*python:(\d+\.\d+)", (ROOT / "Dockerfile").read_text("utf-8"), re.M
    )
    if python is None:
        raise SystemExit("the Dockerfile states no Python version")
    return {
        "building_blocks": {n: locked[n] for n in BUILDING_BLOCKS}
        | {"python": python.group(1)},
        "distributions": distributions,
        "environment": _environment(),
        "logins": LOGINS,
        # Kernel tables share `public` with an app; a module's tables have
        # their own schema, so only these names can be taken.
        "tables": sorted(_kernel_tables()),
    }


def rendered() -> str:
    return json.dumps(build(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    text = rendered()
    if "--check" in sys.argv:
        sys.exit(0 if TARGET.read_text("utf-8") == text else 1)
    TARGET.write_text(text, "utf-8")
