"""New records, links and actions are complete; old ones may only improve.

``docs/completeness.json`` holds, for each, the questions it leaves unanswered.
The check compares the tree with the version it started from. There is no list
of exceptions, and without a base to compare with it refuses.

    python scripts/module_catalog.py --completeness-check <base commit>
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Final

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

ROOT: Final = Path(__file__).resolve().parents[1]
FILE: Final = ROOT / "docs" / "completeness.json"
PARTS: Final = ("records", "links", "actions")


def state(data: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """What is unanswered now, from the register's gathered data."""
    from scripts.completeness_register import completeness_rows
    from scripts.lifecycle_register import NOT_SAID

    return {
        "records": {
            r["kind"]: r["silent"].replace("relationships", "").split()
            for r in completeness_rows(data)
        },
        "links": {
            name: sorted(k for k, v in said.items() if v == NOT_SAID)
            for name, said in data["contracts"].items()
        },
        "actions": {
            a["action"]: ["undone"] if a["undone"] == NOT_SAID else []
            for a in data["lifecycle"][1]
        },
    }


def render_state(data: dict[str, Any]) -> str:
    return json.dumps(state(data), indent=1, sort_keys=True) + "\n"


def refusals(
    before: dict[str, dict[str, list[str]]], after: dict[str, dict[str, list[str]]]
) -> list[str]:
    out = []
    for part in PARTS:
        old, new = before[part], after[part]
        for name, silent in sorted(new.items()):
            if name not in old and silent:
                out.append(f"new {part[:-1]} {name} leaves {', '.join(silent)}")
            elif lost := sorted(set(silent) - set(old.get(name, silent))):
                out.append(f"{name} lost its answer to {', '.join(lost)}")
    total = {
        side: sum(len(v) for part in PARTS for v in held[part].values())
        for side, held in (("before", before), ("after", after))
    }
    if total["after"] > total["before"]:
        out.append(f"not said rose from {total['before']} to {total['after']}")
    return out


def check(data: dict[str, Any], base: str) -> int:
    """0: holds. 1: refused. 2: nothing to compare with."""
    found = subprocess.run(
        ["git", "show", f"{base}:docs/completeness.json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if found.returncode:
        print(f"completeness: {base} holds no docs/completeness.json to compare with")
        return 2
    out = refusals(json.loads(found.stdout), state(data))
    for line in out:
        print(line)
    print(f"completeness: {len(out)} refused against {base}")
    return 1 if out else 0
