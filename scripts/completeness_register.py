"""The completeness standard, area by record kind, from what the code shows.

Answers: ``from the framework`` (a shared part does it for this kind),
``said by the owner`` (a declaration of this kind), ``worked out``, ``none``
(an offer nobody declared, or nothing declared to check: an answer, not work),
``doesn't apply, because ...`` and ``not said``, which is the work. No figure
adds areas up.
"""

from __future__ import annotations

from typing import Any, Final

from scripts.lifecycle_register import BY_HAND as MADE_BY_HAND
from scripts.lifecycle_register import NOT_SAID, OPERATIONS, SAID

FRAMEWORK: Final = "from the framework"
OWNER: Final = "said by the owner"
WORKED: Final = "worked out"
NONE: Final = "none"
#: What every record must answer, per owner at the top of the table.
DUTIES: Final = (
    ("make", "Make"),
    ("change", "Change"),
    ("remove", "End"),
    ("restore", "Back"),
    ("undo", "Actions undone"),
    ("relationships", "Relationships"),
)
NO: Final = "doesn't apply, because "

AREAS: Final = (
    ("operations", "Operations, end, restore, keeping"),
    ("checks", "Checks, uniqueness"),
    ("steps", "States and steps"),
    ("rights", "Rights"),
    ("relationships", "Relationships"),
    ("history", "History, versions"),
    ("roads", "Import, export, API"),
    ("bulk", "Bulk"),
    ("files", "Files, comments, tasks"),
    ("mentions", "Mentions"),
    ("automation", "Messages, automation"),
    ("reports", "Reports, measures"),
    ("papers", "Papers"),
    ("settings", "Settings"),
    ("company", "Company, module off and on"),
)
STAGES: Final = (
    "Defined",
    "Implemented",
    "Joined",
    "Reviewed",
    "Test written",
    "Passed",
    "Accepted",
)
_ANSWERS: Final = (FRAMEWORK, OWNER, WORKED, NONE, "doesn't apply", NOT_SAID)


def _unique_or_checked(table: Any) -> bool:
    import sqlalchemy as sa

    plain = {"id", "tenant_id"}
    for held in table.constraints:
        if isinstance(held, sa.CheckConstraint):
            return True
        if isinstance(held, sa.UniqueConstraint):
            if {c.name for c in held.columns} - plain:
                return True
    return any(
        index.unique and {c.name for c in index.columns} - plain
        for index in table.indexes
    )


#: Columns the framework or the database fills.
_SYSTEM: Final = frozenset(
    "id tenant_id created_at updated_at created_by updated_by version "
    "deleted_at bin_entry_id".split()
)


def needed_information(kind: Any, table: Any) -> dict[str, str]:
    """What the columns and the kind's ``must`` say of a record's needed
    information. A company's own rules are data and are not here."""
    life = kind.lifecycle
    state = getattr(life, "field", "")
    own = [c for c in table.columns if c.name != "tenant_id"]
    system = [c for c in own if c.name in _SYSTEM or c.name == state]
    needed = [
        c
        for c in own
        if c not in system
        and not c.nullable
        and c.default is None
        and c.server_default is None
    ]
    linked = [c.name for c in needed if c.name.endswith("_id") or c.foreign_keys]
    rules, at_steps = [], []
    for need in kind.must:
        words = " or ".join(need.names) + (" if so" if need.when else "")
        if need.at:
            at_steps.append(f"{words} at {', '.join(need.at)}")
        else:
            rules.append(words)
    return {
        "rules": "; ".join(rules).replace("|", "/") or NONE,
        "at_steps": "; ".join(at_steps).replace("|", "/") or NONE,
        "fields": str(len(own)),
        "needed": ", ".join(c.name for c in needed) or NONE,
        "system": str(len(system)),
        "needed_links": ", ".join(linked) or NONE,
    }


def render_needed(rows: list[dict[str, str]]) -> list[str]:
    out = [
        "",
        "## Needed information",
        "",
        "Needed always: not empty in the database and without a first value. A"
        " link is a column that is a key or ends in `_id`. By rule and at a step:"
        " the kind's `must` (`if so`: under its condition); `none` is none"
        " declared. A company's own rules are data and are not here.",
        "",
        "| Record | Fields | Needed always | Made by the system | Needed links "
        "| By rule | At a step |",
        "|---|---|---|---|---|---|---|",
    ]
    out += [
        f"| {r['kind']} | {r['fields']} | {r['needed']} | {r['system']} "
        f"| {r['needed_links']} | {r['rules']} | {r['at_steps']} |"
        for r in rows
    ]
    return out


def completeness_rows(data: dict[str, Any]) -> list[dict[str, str]]:
    """One row per record kind: the areas, then the seven stages. The
    application must be loaded."""
    from dotmac_kernel.audit_columns import declaration_of
    from dotmac_kernel.doctype_resource import all_resources
    from dotmac_kernel.relationships import _dotted, declared_kinds
    from dotmac_kernel.report_declarations import ReportDefinition

    resources = {r.model.__kind__.code: r for r in all_resources()}
    operations = {row["kind"]: row for row in data["lifecycle"][0]}
    reported = {
        c.entry.shape.dataset
        for m in data["manifests"]
        for c in m.contributions
        if isinstance(c.entry, ReportDefinition)
    }
    composed = {m.code for m in data["manifests"]}
    undone: dict[str, int] = {}
    for one in data["lifecycle"][1]:
        undone[one["kind"]] = undone.get(one["kind"], 0) + (one["undone"] == NOT_SAID)
    linked: dict[str, list[str]] = {}
    for r in data["relationships"]:
        linked.setdefault(r.source, []).append(r.id)
    rows = []
    for code, (kind, table) in declared_kinds().items():
        dotted = _dotted(kind)
        owner = dotted.partition(".")[0]
        item = resources.get(code)
        life = kind.lifecycle
        said = dict.fromkeys((name for name, _ in AREAS), NONE)

        ops = operations[dotted]
        duty = {name: ops[name] for name, _ in OPERATIONS}
        duty["undo"] = NOT_SAID if undone.get(dotted) else WORKED
        if NOT_SAID in duty.values():
            said["operations"] = NOT_SAID
        elif any(str(v).startswith((SAID, MADE_BY_HAND)) for v in duty.values()):
            said["operations"] = OWNER
        else:
            said["operations"] = WORKED
        if _unique_or_checked(table):
            said["checks"] = OWNER
        if life.actions or life.running:
            said["steps"] = OWNER
        elif life.none_because:
            said["steps"] = NO + life.none_because.replace("|", "/")
        said["rights"] = OWNER  # a kind can't be declared without both
        mine = linked.get(dotted, [])
        if not mine:
            said["relationships"] = NO + "the register has none from it"
        elif all(name in data["specified"] for name in mine):
            said["relationships"] = OWNER
        else:
            said["relationships"] = NOT_SAID
        duty["relationships"] = said["relationships"]
        audit = declaration_of(table)
        if audit is None:
            said["history"] = NOT_SAID
        else:
            said["history"] = FRAMEWORK if audit.record else OWNER
        if kind.screen_only:
            said["roads"] = NO + kind.screen_only.replace("|", "/")
        elif kind.no_import or kind.no_export:
            said["roads"] = OWNER
        elif item is not None:
            said["roads"] = FRAMEWORK
        if any(a.bulk for a in life.actions):
            said["bulk"] = OWNER
        if kind.files is not None:
            said["files"] = OWNER
        if any(a.asks or a.follows or a.by_rule for a in life.actions):
            said["automation"] = OWNER
        if item is not None and item.data.code in reported:
            said["reports"] = OWNER
        if item is not None and item.papers:
            said["papers"] = OWNER
        shared = item is not None and "tenant_id" in table.columns
        said["company"] = FRAMEWORK if shared else NOT_SAID
        rows.append(
            {
                "kind": dotted,
                "owner": owner,
                **said,
                **needed_information(kind, table),
                "silent": " ".join(k for k, _ in DUTIES if duty[k] == NOT_SAID),
                "Defined": "yes",
                "Implemented": "yes" if item is not None else "no",
                "Joined": "yes" if owner in composed else "no",
                "Reviewed": "no",
                # the shared cases of every composed resource are run by one test
                "Test written": "yes" if item is not None else "no",
                "Passed": "no",
                "Accepted": "no",
            }
        )
    return sorted(rows, key=lambda r: r["kind"])


def render_completeness(rows: list[dict[str, str]]) -> list[str]:
    owners: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        owners.setdefault(row["owner"], []).append(row)

    def silent(held: list[dict[str, str]]) -> str:
        return " | ".join(
            str(sum(1 for r in held if name in r["silent"].split()))
            for name, _ in DUTIES
        )

    heads = [heading for _, heading in AREAS]
    out = [
        "## Completeness, area by record",
        "",
        "`not said` is the work. Nothing here is a score, and no figure adds areas"
        " up.",
        "",
        "Records that leave a duty unanswered, per owner:",
        "",
        "| Owner | Records | " + " | ".join(h for _, h in DUTIES) + " |",
        "|" + "---|" * (len(DUTIES) + 2),
        f"| all | {len(rows)} | {silent(rows)} |",
    ]
    out += [
        f"| {owner} | {len(held)} | {silent(held)} |"
        for owner, held in sorted(owners.items())
    ]
    out += [
        "",
        "| Area | " + " | ".join(_ANSWERS) + " |",
        "|" + "---|" * (len(_ANSWERS) + 1),
    ]
    out += [
        f"| {heading} | "
        + " | ".join(
            str(sum(1 for r in rows if r[name].startswith(answer)))
            for answer in _ANSWERS
        )
        + " |"
        for name, heading in AREAS
    ]
    out += [
        "",
        f"Stages, of {len(rows)} kinds. Implemented: the framework draws it."
        " Joined: the example application composes it. Test written: the shared"
        " cases of its forms and steps; removing and restoring have none. Passed:"
        " from a real run only. Reviewed and accepted: nobody is recorded.",
        "",
        "| " + " | ".join(STAGES) + " |",
        "|" + "---|" * len(STAGES),
        "| "
        + " | ".join(str(sum(1 for r in rows if r[s] == "yes")) for s in STAGES)
        + " |",
    ]
    columns = [*heads, *STAGES]
    out += [
        "",
        "### Every record",
        "",
        "| Record | " + " | ".join(columns) + " |",
        "|" + "---|" * (len(columns) + 1),
    ]
    out += [
        f"| `{r['kind']}` | "
        + " | ".join([*(r[n] for n, _ in AREAS), *(r[s] for s in STAGES)])
        + " |"
        for r in rows
    ]
    return out
