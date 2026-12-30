"""The nine items of the capability audit of 27 December, and the 12.6 work
still to do, for the register's front page.

What the register itself knows is counted here and now. What only the audit's
source scan knows is read from its saved files, with the commit they are of.
``--check`` fails when a difference in ``drift.csv`` has no word, or a word has
no difference."""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "docs" / "inventories" / "composability" / "capabilities"
#: One word for each difference. Kept by people; the audit writes the rest.
WORDS = ROOT / "docs" / "inventories" / "drift_words.csv"
SAID = ("installed", "left out", "to register")
_ASKED = ("read", "write", "visibility", "transaction", "after_fault", "module_on")


def _rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as held:
        return list(csv.DictReader(held))


def refusals(drift: list[dict[str, str]], words: list[dict[str, str]]) -> list[str]:
    said = {(w["area"], w["key"]): w for w in words}
    found = {(d["area"], d["key"]) for d in drift}
    out = [f"{a} {k}: no word" for a, k in sorted(found - set(said))]
    out += [f"{a} {k}: no longer differs" for a, k in sorted(set(said) - found)]
    out += [
        f"{a} {k}: a word is one of {', '.join(SAID)}, with a reason"
        for (a, k), w in sorted(said.items())
        if w["word"] not in SAID or not w["reason"].strip()
    ]
    return out


def render_work(data: dict[str, Any], not_said: str, listed: str) -> list[str]:
    """Stage 12.6 as work: tables to define, points to word, single ones."""
    contracts = data["contracts"]
    open_ = [
        r
        for r in data["relationships"]
        if any(contracts[r.id][name] == not_said for name in _ASKED)
    ]
    tables = [r for r in open_ if r.type in ("link", "child")]
    points = [r for r in open_ if r.type == "extension"]
    single = len(open_) - len(tables) - len(points)
    only = sum(
        any(str(v).startswith(listed) for v in contracts[r.id].values())
        for r in data["relationships"]
    )
    return [
        "## Stage 12.6: what is left to say",
        "",
        "| Work | Left | Relationships it answers |",
        "|---|---|---|",
        f"| Tables to define | {len({r.source for r in tables})} | {len(tables)} |",
        f"| Points to word | {len({r.target for r in points})} | {len(points)} |",
        f"| Single ones | {single} | {single} |",
        "",
        f"Said, only listed (shown, not yet refused): {only}.",
        "",
        "Said by the owner by hand, names checked and not proven: "
        f"{_by_hand(data)}.",
        "",
        f"Of the specified, by hand: {_by_hand(data, data['specified'])}. A writer "
        f"named only as a function (said, not enforced): {_only_said(data)}.",
        "",
    ]


def _by_hand(data: dict[str, Any], of: Any = None) -> int:
    return sum(
        any(str(v).startswith("by hand: ") for v in said.values())
        for row, said in data["contracts"].items()
        if of is None or row in of
    )


def _only_said(data: dict[str, Any]) -> int:
    return sum(
        "said, not enforced" in str(said.get("write"))
        for said in data["contracts"].values()
    )


def render_items(data: dict[str, Any], not_said: str) -> list[str]:
    contracts = data["contracts"].values()
    records = _rows(AUDIT / "records.csv")
    drift = _rows(AUDIT / "drift.csv")
    snapshot = AUDIT / "snapshot.md"
    text = snapshot.read_text("utf-8") if snapshot.is_file() else ""
    commit = re.search(r"Source commit ([0-9a-f]{10})", text)

    def count(field: str, value: str) -> int:
        return sum(row.get(field) == value for row in records)

    def said(name: str) -> int:
        return sum(c[name] == not_said for c in contracts)

    areas = {
        area: sum(d["area"] == area for d in drift)
        for area in ("record", "records", "actions", "links")
    }
    unsaid = len(refusals(drift, _rows(WORDS)))
    stepped = sum(
        (row.get("at_step"), row.get("by_rule")) != ("none", "none") for row in records
    )
    items = (
        (
            "PC-01",
            "Inventories that differ",
            f"{areas['record']} source keys, {areas['records']} records, "
            f"{areas['actions']} actions, {areas['links']} links; "
            f"without a word: {unsaid}",
            "audit",
        ),
        (
            "PC-02",
            "Relationships with an open question",
            f"{sum(not_said in c.values() for c in contracts)} of {len(contracts)}"
            f"; read {said('read')}, write {said('write')}, "
            f"who sees {said('visibility')}",
            "register",
        ),
        (
            "PC-03",
            "Records with an operation open",
            f"{count('operations', 'open')}; end {count('end', 'not said')}, "
            f"restore {count('restore', 'not said')}, an action without a reversal "
            f"answer on {sum(bool(row.get('undo_open')) for row in records)}",
            "audit",
        ),
        (
            "PC-04",
            "Imports to review",
            f"dynamic choice {count('import', 'dynamic choice')}, create path "
            f"{count('import', 'check create path')}, manual "
            f"{count('import', 'manual review')}",
            "audit",
        ),
        (
            "PC-05",
            "Exports and API to reconcile",
            f"export candidates {count('export', 'candidate')}, API candidates "
            f"{count('api', 'candidate')}",
            "audit",
        ),
        (
            "PC-06",
            "Compulsory fields on every road",
            f"records with a step or rule need: {stepped}",
            "audit",
        ),
        (
            "PC-07",
            "Switching a module off and on",
            f"off not said {said('module_off')}, on again {said('module_on')}, "
            f"after a fault {said('after_fault')}; dependency warnings "
            f"{len(data['undeclared'])}",
            "register",
        ),
        (
            "PC-08",
            "Optional capabilities",
            ", ".join(
                f"{name} {count(name, 'declared')}"
                for name in ("files", "bulk", "automation", "reports", "rendering")
            ),
            "audit",
        ),
        (
            "PC-09",
            "Cases written and passed (phase 13)",
            f"{len(data['written'])} of {len(contracts)} relationships written",
            "register",
        ),
    )
    link = "inventories/composability/capabilities/README.md"
    return [
        "## Capability audit of 27 December: nine items",
        "",
        f"Decisions and the first review's figures: [the audit]({link}). "
        "`register`: counted now. `audit`: as at its snapshot "
        f"({commit.group(1) if commit else 'none'}).",
        "",
        "| Item | What is open | Now | From |",
        "|---|---|---|---|",
        *("| " + " | ".join(row) + " |" for row in items),
        "",
    ]


def main() -> int:
    drift = AUDIT / "drift.csv"
    if not drift.is_file():
        # no file would read as no differences
        print(f"{drift}: missing; run refresh.py --write", file=sys.stderr)
        return 1
    found = refusals(_rows(drift), _rows(WORDS))
    for line in found:
        print(line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
