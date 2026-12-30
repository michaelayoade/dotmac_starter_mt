"""Merge-base gate: a module's allocation must be merged BEFORE its source.

## Why a merge-base gate, and not a test

Namespace uniqueness is a property of the CANONICAL ledger, not of any one
working tree. No check a branch runs on itself can see a sibling branch, which
is exactly how three unmerged trains — `sales`, `support_access` and
`service_access_policy` — each allocated `prefix="sa"` and each stayed green.
`tests/unit/test_namespaces.py` proves the tree it runs in is self-consistent;
two parallel branches satisfy it simultaneously and still collide at merge.

The only thing that serializes allocation is comparing a branch against what is
already merged:

    for every module whose SOURCE this branch changes,
    that module's ledger row must ALREADY EXIST at the merge base.

A branch that adds a ledger row and no module source passes vacuously — that is
the allocation-only change, and it is what makes the prefix real for everybody.
A branch that adds an allocation together with its migrations fails: at its own
merge base the row does not exist yet. A later branch editing an
already-allocated module passes. So allocation lands first, on its own, where a
duplicate is a visible conflict in one file rather than a surprise at merge with
a reviewed lineage to rename.

## Classification decides what is gated

Read from the package's `EXTRACTION.toml` AT THE BRANCH HEAD, never from the
working tree and never inferred from the layout:

- `optional-module` — gated. It must resolve a ledger row, unless its manifest
  is genuinely stateless (declares no `short_code`/`migration_prefix`), which
  is a module that owns no namespace and therefore needs no allocation.
- `stateless-protocol-adapter` (connectors, OIDC) — allowed with no row.
- `stateless-sql-adapter` (the FreeRADIUS connector) — allowed with no row.
  Its rows live in the provider's schema; it owns no namespace to allocate.
- `stateless-contract-catalogue` (owner contract catalogues) — allowed with no
  row. It is data, not an adapter: it holds canonical schema bytes and digests
  and reaches no provider at all, so it owns no namespace to allocate.
- `presentation-foundation` (`dotmac-ui`) — allowed with no row.
- `universal-facility` (`dotmac-kernel`) — allowed with no row; it owns the
  grandfathered host lineage in `public` and declares no installable manifest.

A package whose classification is missing or unreadable FAILS. Classifying by
directory name or by "does it have a manifest" is what made the first version
fail open, and an unclassifiable package is precisely the case where guessing
is least safe.

## Deletion

Deleting a module package passes: its ledger row is a PERMANENT reservation,
deliberately never reclaimed, so a retired prefix can never be handed to a
different owner and collide with rows still live in a deployed database. A
rename is a deletion plus an addition, and the added side is checked normally.

## The second half: allocation against allocation

The merge-base rule above serializes SOURCE behind ALLOCATION. It cannot
serialize one allocation behind another, because both sides only add rows and
adding a row never conflicts with adding a different row. Two sibling branches
off one base — one appending at the tail, one inserting mid-list with a
DUPLICATE prefix — merge under `git merge-tree` with exit 0, and the resulting
ledger holds two rows claiming the same prefix.

That merges clean because the ledger offers nothing to conflict on: an
order-insensitive tuple, a list `__all__`, a set literal of pinned owners, an
unordered markdown table. A counter would not fix it — two branches can both
change 90 to 91 on identical text and merge just as cleanly. So the ledger
carries `MIGRATION_OWNER_LEDGER_DIGEST`, a digest of its CONTENT, and this gate
requires every commit that changes a row to move it. Two different additions
then necessarily write two different strings on one line, which git refuses.

This half is textual and AST-only: it compares the row set and the literal at
two revisions, and never executes either blob. Whether the literal is CORRECT
for the tree it sits in is a different question, answered in-tree by
`verify_migration_owner_ledger_digest()` — a gate that cannot see a sibling
branch and an in-tree check that cannot see git, each doing only what it can.

## The one-time transition

The digest cannot always have existed. Exactly one branch has a merge base with
no digest to compare against — the one that introduces it — and that branch is
checked DIFFERENTLY rather than not at all: it must introduce a well-formed
digest over an UNCHANGED row set. An allocation smuggled into that step is
refused, because its row would be the only row in the ledger's history that no
digest ever serialized, and no later gate could tell it apart from a row that
had always been there. Land the digest alone first, then allocations on top.

Exit status is 0 when serialized, 1 on a violation, 2 when the gate could not
establish an answer — an indeterminate gate must never read as a pass, and a
gate that read the ledger and rejected it must not read as indeterminate.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
import tomllib

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

LEDGER_PATH = "packages/dotmac-kernel/src/dotmac_kernel/namespaces.py"
DIGEST_NAME = "MIGRATION_OWNER_LEDGER_DIGEST"
# `cv1:` + 64 lowercase hex. Kept as a pattern, not a length check, so a
# truncated or hand-typed literal is refused as MALFORMED rather than compared.
DIGEST_PATTERN = re.compile(r"\Acv1:[0-9a-f]{64}\Z")

# `MigrationOwner`'s fields in declaration order, so a positional row is read
# the same way a keyword row is.
OWNER_FIELDS = (
    "owner",
    "prefix",
    "branch_label",
    "db_schema",
    "legacy_revision_pattern",
    "provides",
)

# Classifications that own a database namespace and must be allocated first.
GATED_CLASSIFICATIONS = frozenset({"optional-module"})
# Classifications that legitimately own no lineage. Enumerated, so a NEW
# classification is an error rather than something that silently skips.
EXEMPT_CLASSIFICATIONS = frozenset(
    {
        "stateless-protocol-adapter",
        "stateless-contract-catalogue",
        "stateless-sql-adapter",
        "presentation-foundation",
        "universal-facility",
    }
)


class GateError(Exception):
    """The gate could not establish an answer; exit 2, never a silent pass."""


def git(*args: str, repo: str | None = None) -> str:
    command = ["git", *(["-C", repo] if repo else []), *args]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise GateError(f"{' '.join(command)} failed: {result.stderr.strip()}")
    return result.stdout


def read_blob(revision: str, path: str, *, repo: str | None = None) -> str | None:
    """File contents at a revision, or None when the path does not exist there."""
    command = ["git", *(["-C", repo] if repo else []), "show", f"{revision}:{path}"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    return result.stdout


def allocated_owners(source: str) -> dict[str, str]:
    """`{owner: branch_label}` for a ledger revision, parsed from the AST.

    AST rather than a regex for the same reason the in-tree scan uses it: a
    pattern recognises one formatting style and reports nothing for anything
    else, which in a gate means failing open.
    """
    owners: dict[str, str] = {}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if (getattr(node.func, "id", None) or getattr(node.func, "attr", None)) != (
            "MigrationOwner"
        ):
            continue
        fields: dict[str, str] = {}
        for keyword in node.keywords:
            if keyword.arg in {"owner", "branch_label"} and isinstance(
                keyword.value, ast.Constant
            ):
                fields[str(keyword.arg)] = str(keyword.value.value)
        positional = [
            argument.value
            for argument in node.args
            if isinstance(argument, ast.Constant)
        ]
        owner = fields.get("owner") or (str(positional[0]) if positional else None)
        if owner is None:
            continue
        label = fields.get("branch_label") or (
            str(positional[2]) if len(positional) > 2 else owner
        )
        owners[owner] = label
    if not owners:
        raise GateError(
            "parsed no MigrationOwner rows from the base ledger — refusing to "
            "report every module as unallocated"
        )
    return owners


def ledger_row_signatures(source: str) -> dict[str, str]:
    """`{owner: normalized-field-text}` for every `MigrationOwner` in a ledger blob.

    Every field is captured, not just `owner`/`branch_label`: repointing an
    existing row's schema or prefix changes the ledger's content and must move
    the digest exactly as adding a row does.

    Fields are read by name, keywords are SORTED, and each value is re-rendered
    through `ast.unparse`. That means reflowing the literal, reordering the
    keyword arguments, or changing the quoting does not read as a content
    change — the gate should demand a new digest when the digest would actually
    move, and no more often, or reviewers learn to bump it reflexively.

    Over-approximates in one direction on purpose: every `MigrationOwner(...)`
    call in the file counts, whether or not it is reachable from
    `MIGRATION_OWNER_LEDGER`. A row constructed and not composed is not a shape
    this ledger has, and guessing wrong here should cost a spurious digest bump
    rather than a missed collision.
    """
    signatures: dict[str, str] = {}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if (getattr(node.func, "id", None) or getattr(node.func, "attr", None)) != (
            "MigrationOwner"
        ):
            continue
        fields: dict[str, str] = {}
        for index, argument in enumerate(node.args):
            if index < len(OWNER_FIELDS):
                fields[OWNER_FIELDS[index]] = ast.unparse(argument)
        for keyword in node.keywords:
            if keyword.arg is not None:
                fields[keyword.arg] = ast.unparse(keyword.value)
        owner = fields.get("owner")
        if owner is None:
            continue
        signatures[owner.strip("\"'")] = repr(sorted(fields.items()))
    if not signatures:
        raise GateError(
            "parsed no MigrationOwner rows from a ledger revision — refusing to "
            "report the ledger as unchanged"
        )
    return signatures


def find_digest(source: str, label: str) -> str | None:
    """The `MIGRATION_OWNER_LEDGER_DIGEST` string literal, or None if absent.

    Absence is returned rather than raised. It has two different meanings the
    caller must tell apart — at the merge base it is the one-time transition
    into a digested ledger, at head it is a removal — and only one of them is
    legitimate. A non-literal value is still a GateError: the gate compares
    revisions without executing either, so a computed digest is genuinely
    indeterminate rather than wrong.
    """
    for node in ast.walk(ast.parse(source)):
        target = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target, value = node.target.id, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            first = node.targets[0]
            if isinstance(first, ast.Name):
                target, value = first.id, node.value
        if target != DIGEST_NAME:
            continue
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            raise GateError(
                f"{label}: {DIGEST_NAME} must be a string literal so it can be "
                "compared across revisions without executing the ledger"
            )
        return value.value
    return None


def digest_violations(base_ledger: str, head_ledger: str) -> list[str]:
    """The ledger's content moved, so its committed digest must have moved too.

    ## The one-time transition

    The digest cannot always have existed, so there is exactly one branch whose
    merge base has no digest to compare against: the bootstrap. It was tempting
    to treat that as "nothing to check", and the first version did — it returned
    early whenever the row set was unchanged, before reading either digest. That
    made the legitimate bootstrap indistinguishable from a head carrying a
    MALFORMED digest, or no digest at all: all three exited 0, and the gate
    printed that every row change had moved the digest, which it had not
    checked. A transition is not the absence of a check; it is a DIFFERENT
    check, and it is allowed to do exactly one thing — introduce a well-formed
    digest over an unchanged ledger. A row change smuggled into it is refused,
    because that row would be the one row in the ledger's history that no digest
    ever serialized.

    Verdicts are violations (exit 1), never `GateError` (exit 2). Indeterminate
    is reserved for what the gate genuinely cannot read; every case here is one
    it read and rejected.
    """
    base = find_digest(base_ledger, "merge base")
    head = find_digest(head_ledger, "head")
    rows_moved = ledger_row_signatures(base_ledger) != ledger_row_signatures(
        head_ledger
    )

    # A head with no digest is refused whether the base had one or not. If the
    # base had one this is a REMOVAL, and a check that disappears along with the
    # thing it checks is the fail-open shape this gate has been bitten by twice.
    # If the base had none this is a bootstrap that did not bootstrap.
    if head is None:
        return [
            f"head declares no {DIGEST_NAME}. "
            + (
                "The merge base declares one, so this branch REMOVES it; the "
                "digest is the only thing that makes two sibling allocation "
                "branches conflict, and a ledger without one is not gated, not "
                "exempt."
                if base is not None
                else "The merge base declares none either, so this branch is "
                "the one-time transition into a digested ledger and must "
                "INTRODUCE it — `migration_owner_ledger_digest()`."
            )
        ]
    if not DIGEST_PATTERN.fullmatch(head):
        return [
            f"{DIGEST_NAME} at head is malformed: {head!r} is not "
            "cv1:<64 lowercase hex digits>. A digest that cannot be compared "
            "serializes nothing, so it is refused rather than trusted."
        ]

    if base is None:
        # THE ONE-TIME TRANSITION. There is no base digest to compare against,
        # so what is checked is the transition itself.
        if rows_moved:
            return [
                f"this branch introduces {DIGEST_NAME} AND changes "
                "MIGRATION_OWNER_LEDGER in the same step. The transition into a "
                "digested ledger must carry the digest alone, over an unchanged "
                "row set: a row added here is the one row no digest ever "
                "serialized, and no later gate can tell it apart from a row that "
                "was always there. Land the digest over today's ledger first, "
                "then the allocation on top of it."
            ]
        return []  # the valid bootstrap: a well-formed digest, rows untouched

    if not rows_moved:
        return []  # no row added, removed or repointed: nothing to serialize
    if head == base:
        return [
            f"this branch changes MIGRATION_OWNER_LEDGER but leaves "
            f"{DIGEST_NAME} at {head}. Recompute it — "
            "`migration_owner_ledger_digest()` — and commit the new value in "
            "the same commit as the row. An unchanged digest is exactly the "
            "shape that lets a sibling allocation merge clean into a duplicate."
        ]
    return []


#: The two ways a module declares itself; both take the allocation as keywords.
MANIFEST_CALLS = ("ModuleManifest", "module_manifest")
ALLOCATION_FIELDS = ("code", "short_code", "migration_prefix", "migration_branch")


def _constant(tree: ast.Module, name: str) -> ast.expr | None:
    """What the file assigns to ``name``, where it binds it once, at the top.
    A name an import binds too is not bound once."""
    if any(
        (alias.asname or alias.name.split(".")[0]) == name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    ):
        return None
    bound = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and node.id == name
        and not isinstance(node.ctx, ast.Load)
    ]
    if len(bound) != 1:
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and bound[0] in node.targets:
            return node.value
        if isinstance(node, ast.AnnAssign) and node.target is bound[0]:
            return node.value
    return None


def _spread(tree: ast.Module, value: ast.expr, label: str) -> dict[str, ast.expr]:
    """The fields a ``**NAME`` hands to the manifest call: NAME is assigned once
    to a ``dict(...)`` or ``{...}`` written out. Any other ``**`` is refused: it
    may hold the fields, and unread they would pass as not declared."""
    refused = GateError(
        f"{label}: a `**` in the module's declaration must be a name the file "
        "assigns once to a dict written out, so the ledger can be checked "
        "statically"
    )
    held = _constant(tree, value.id) if isinstance(value, ast.Name) else None
    if isinstance(held, ast.Dict):
        if not all(
            isinstance(key, ast.Constant) and isinstance(key.value, str)
            for key in held.keys
        ):
            raise refused
        pairs = [
            (str(key.value), entry)  # type: ignore[union-attr]
            for key, entry in zip(held.keys, held.values, strict=True)
        ]
    elif (
        isinstance(held, ast.Call)
        and isinstance(held.func, ast.Name)
        and held.func.id == "dict"
        and not held.args
        and all(kw.arg for kw in held.keywords)
    ):
        pairs = [(str(kw.arg), kw.value) for kw in held.keywords]
    else:
        raise refused
    fields = {name: entry for name, entry in pairs if name in ALLOCATION_FIELDS}
    if any(
        not isinstance(entry, ast.Constant) or not isinstance(entry.value, str)
        for entry in fields.values()
    ):
        raise refused
    return fields


def declaring_file(
    revision: str, path: str, source: str, *, repo: str | None = None
) -> tuple[str, str]:
    """(path, source) of the file that declares the module. A manifest.py that
    declares nothing and imports from the package's own ``declared`` adds to
    the module declared there; any other is left to be refused."""
    package = path.split("/")[-2]
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return path, source  # declared_allocation says so
    nodes = list(ast.walk(tree))
    declares = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in MANIFEST_CALLS
        for node in nodes
    )
    if not declares and any(
        isinstance(node, ast.ImportFrom) and node.module == f"{package}.declared"
        for node in nodes
    ):
        beside = f"{path.rsplit('/', 1)[0]}/declared.py"
        found = read_blob(revision, beside, repo=repo)
        if found is not None:
            if any(
                isinstance(node, ast.Call)
                and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
                == "replace"
                and any(
                    kw.arg is None or kw.arg in ALLOCATION_FIELDS
                    for kw in node.keywords
                )
                for node in nodes
            ):
                raise GateError(
                    f"{path} adds to the module of declared.py and sets an "
                    "allocation field itself; declare it in one place"
                )
            return beside, found
    return path, source


def declared_allocation(source: str, label: str) -> dict[str, str | None]:
    """What a manifest DECLARES, parsed fail-closed. Raises on anything unclear."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise GateError(f"cannot parse {label}: {exc}") from exc
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in MANIFEST_CALLS
    ]
    if len(calls) != 1:
        raise GateError(
            f"{label} declares {len(calls)} ModuleManifest(...) or "
            "module_manifest(...) calls; one "
            "package declares exactly one module"
        )
    spread: dict[str, ast.expr] = {}
    for keyword in calls[0].keywords:
        if keyword.arg is None:
            spread |= _spread(tree, keyword.value, label)
    declared: dict[str, str | None] = {}
    for field in ALLOCATION_FIELDS:
        values = [kw.value for kw in calls[0].keywords if kw.arg == field]
        values += [spread[field]] if field in spread else []
        if not values:
            declared[field] = None
            continue
        value = values[0]
        if isinstance(value, ast.Name):
            value = _constant(tree, value.id) or value
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            raise GateError(
                f"{label}: {field} must be a string literal, or a name the file "
                "assigns once to one, so the ledger can be checked statically"
            )
        declared[field] = value.value
    return declared


def classify(revision: str, package: str, *, repo: str | None = None) -> str | None:
    """The package's declared classification at `revision`; None if deleted."""
    dossier = read_blob(revision, f"packages/{package}/EXTRACTION.toml", repo=repo)
    if dossier is None:
        return None  # package does not exist at head: a deletion
    try:
        parsed = tomllib.loads(dossier)
    except tomllib.TOMLDecodeError as exc:
        raise GateError(
            f"packages/{package}/EXTRACTION.toml is unreadable: {exc}"
        ) from exc
    classification = parsed.get("classification")
    if not isinstance(classification, str) or not classification:
        raise GateError(
            f"packages/{package}/EXTRACTION.toml declares no `classification`; "
            "the gate will not guess whether a package owns a namespace"
        )
    return classification


def run_gate(base: str, head: str = "HEAD", *, repo: str | None = None) -> list[str]:
    """Violations for `base..head`. Empty means serialized. Raises on GateError."""
    merge_base = git("merge-base", base, head, repo=repo).strip()
    if not merge_base:
        raise GateError(f"no merge base between {base} and {head}")

    ledger_at_base = read_blob(merge_base, LEDGER_PATH, repo=repo)
    if ledger_at_base is None:
        raise GateError(f"no {LEDGER_PATH} at merge base {merge_base}")
    ledger_at_head = read_blob(head, LEDGER_PATH, repo=repo)
    if ledger_at_head is None:
        raise GateError(f"no {LEDGER_PATH} at head {head}")
    violations: list[str] = digest_violations(ledger_at_base, ledger_at_head)

    touched: dict[str, str] = {}
    for path in git("diff", "--name-only", f"{merge_base}..{head}", repo=repo).split(
        "\n"
    ):
        parts = path.split("/")
        # packages/<pkg>/src/... — module SOURCE only. A dossier, README or
        # changelog describes a module without being it.
        if len(parts) >= 4 and parts[0] == "packages" and parts[2] == "src":
            touched.setdefault(parts[1], path)
    if not touched:
        # An allocation-only branch changes no module source and passes the
        # merge-base half vacuously — but it is precisely the branch the digest
        # half exists for, so return ITS verdict rather than a bare pass.
        return violations

    owners = allocated_owners(ledger_at_base)
    labels = set(owners.values())

    for package, example in sorted(touched.items()):
        classification = classify(head, package, repo=repo)
        if classification is None:
            # Pure deletion. The ledger reservation is permanent and stays.
            continue
        if classification in EXEMPT_CLASSIFICATIONS:
            continue
        if classification not in GATED_CLASSIFICATIONS:
            violations.append(
                f"{package}: unknown classification {classification!r}; teach "
                "the gate whether it owns a namespace"
            )
            continue

        listing = git(
            "ls-tree", "-r", "--name-only", head, f"packages/{package}/", repo=repo
        )
        manifests = [
            line
            for line in listing.split("\n")
            if line.endswith("/manifest.py") and line.count("/") == 4
        ]
        if len(manifests) != 1:
            violations.append(
                f"{package}: optional-module changing source ({example}) with "
                f"{len(manifests)} manifest.py; its allocation cannot be checked"
            )
            continue
        source = read_blob(head, manifests[0], repo=repo)
        if source is None:
            violations.append(f"{package}: cannot read {manifests[0]} at head")
            continue
        path, source = declaring_file(head, manifests[0], source, repo=repo)
        declared = declared_allocation(source, path)

        if declared["short_code"] is None and declared["migration_prefix"] is None:
            continue  # genuinely stateless module: owns no namespace

        # Resolve by module `code`, then by `migration_branch` against the
        # ledger's `branch_label`. The branch label is the immutable lineage
        # identity, so a module whose code was renamed after allocation still
        # resolves to the row it already owns instead of looking unallocated.
        code = declared["code"]
        branch = declared["migration_branch"]
        if (code is not None and code in owners) or (
            branch is not None and branch in labels
        ):
            continue
        violations.append(
            f"{package}: changes module source ({example}) but neither code "
            f"{code!r} nor migration_branch {branch!r} has a ledger row at the "
            f"merge base {merge_base[:12]}"
        )
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Serialized allocation gate.")
    parser.add_argument(
        "--base",
        required=True,
        help="immutable base commit SHA (never a moving branch ref)",
    )
    parser.add_argument("--head", default="HEAD")
    arguments = parser.parse_args()

    violations = run_gate(arguments.base, arguments.head)
    if violations:
        print("allocation is not serialized:\n", file=sys.stderr)
        for violation in violations:
            print(f"  - {violation}", file=sys.stderr)
        print(
            "\nUniqueness is decided in the canonical ledger; a branch cannot "
            "see a sibling branch's claim on the same prefix. So merge an "
            "allocation-only change to the ledger first, then the module "
            f"source — and make every row change move {DIGEST_NAME}, which is "
            "what turns two sibling allocations into a conflict instead of a "
            "clean merge into a duplicate.",
            file=sys.stderr,
        )
        return 1
    print(
        "allocation gate: every changed module was allocated at the merge base, "
        f"and the ledger's {DIGEST_NAME} is well-formed at head and consistent "
        "with whether the row set moved"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GateError as error:
        print(f"allocation gate could not run: {error}", file=sys.stderr)
        sys.exit(2)
