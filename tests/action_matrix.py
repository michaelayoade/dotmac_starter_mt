"""A role matrix built from the declarations.

For every action of a list, for every role, post VALID values and compare what the
server does with what is declared: the action's permission, the module manifest's
``default_roles`` for that permission, and an expectation written here from the
manifest's own description of the permission (so a declaration that disagrees with
its manifest fails). An action without a valid sample fails the test: nobody can
add an action the matrix does not know how to run.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from typing import Any

from dotmac_kernel.list_action import DONE, ActionForbidden, run_action
from dotmac_kernel.list_bulk import BulkForbidden, preview_bulk, run_bulk
from dotmac_kernel.lists import ActionKind, ListContext, ListSpec, counted_seal

ROLES = ("agent", "supervisor", "admin")
#: The reasons a bulk preview may give for leaving a record out; each has a word
#: in the shared list words (``skip_<reason>``).
SKIP_REASONS = frozenset({"not_found", "not_applicable", "no_version", "own_account"})
_keys = iter(range(1_000_000))


def role_permissions(*modules: Any) -> dict[str, frozenset[str]]:
    """What each role holds by default, from the manifests."""
    held: dict[str, set[str]] = {role: set() for role in ROLES}
    for permission in (p for module in modules for p in module.permissions):
        for role in permission.default_roles:
            if role in held:
                held[role].add(permission.code)
    return {role: frozenset(codes) for role, codes in held.items()}


def run_matrix(
    *,
    spec: ListSpec,
    module: Any,
    expected: Mapping[str, frozenset[str]],
    samples: Mapping[str, Mapping[str, str]],
    make_ctx: Callable[[frozenset[str]], ListContext],
    prepare: Callable[[str, ListContext], tuple[str, Any]],
    commit: Callable[[], None],
    dependencies: tuple[Any, ...] = (),
) -> list[tuple[str, str, bool]]:
    """Run every action as every role. ``expected`` maps an action code to the roles
    that may use it (from the manifest's description); ``prepare`` makes a fresh
    record in a state where the action applies and returns ``(id, version)``."""
    # An action may ask for a right that a module this one depends on declares.
    perms = role_permissions(module, *dependencies)
    declared = {p.code for m in (module, *dependencies) for p in m.permissions}
    seen: list[tuple[str, str, bool]] = []
    for action in spec.actions:
        assert action.permission in declared, (action.code, "permission not declared")
        assert action.code in samples, f"no valid sample for action {action.code!r}"
        assert action.code in expected, f"no expectation for action {action.code!r}"
        for role in ROLES:
            ctx = make_ctx(perms[role])
            record_id, version = (
                prepare(action.code, ctx) if action.on == "record" else ("", None)
            )
            holds = ctx.can(spec.read) and ctx.can(action.permission)
            # the declaration and the manifest's default_roles agree with the
            # expectation written from the manifest's description
            assert holds == (role in expected[action.code]), (action.code, role)
            ctx = dataclasses.replace(ctx, permissions=perms[role])
            counted = None
            if action.how is ActionKind.HARD and holds:
                record = spec.reader.records(ctx, [record_id])[record_id]
                numbers = action.counts(ctx, record)
                counted = counted_seal(ctx, action.code, record_id, numbers)
            try:
                run_action(
                    ctx,
                    spec,
                    action.code,
                    record_id,
                    dict(samples[action.code]),
                    version,
                    key=f"matrix-{next(_keys)}",
                    counted=counted,
                )
                done = True
            except ActionForbidden:
                done = False
            commit()
            assert done == holds, (action.code, role, "done" if done else "refused")
            seen.append((action.code, role, done))
    return seen


def run_bulk_matrix(
    *,
    spec: ListSpec,
    module: Any,
    expected: Mapping[str, frozenset[str]],
    samples: Mapping[str, Mapping[str, str]],
    make_ctx: Callable[[frozenset[str]], ListContext],
    prepare: Callable[[str, ListContext], tuple[str, Any]],
    commit: Callable[[], None],
    dependencies: tuple[Any, ...] = (),
) -> list[tuple[str, str, bool]]:
    """Every action declared bulk, as every role, through the bulk road (preview,
    then run). The set of roles that may use it is the same as for one record:
    a role refused one by one is refused in bulk, and a role that may is done."""
    perms = role_permissions(module, *dependencies)
    key = b"matrix-bulk-key-matrix-bulk-key-01"
    seen: list[tuple[str, str, bool]] = []
    bulk_actions = [a for a in spec.actions if a.bulk]
    assert bulk_actions, "the list declares no bulk action"
    for action in bulk_actions:
        assert action.code in samples, f"no valid sample for action {action.code!r}"
        for role in ROLES:
            ctx = dataclasses.replace(make_ctx(perms[role]), permissions=perms[role])
            record_id, _ = prepare(action.code, ctx)
            try:
                preview = preview_bulk(
                    ctx,
                    spec,
                    action.code,
                    [record_id],
                    key=key,
                    values=dict(samples[action.code]),
                )
                # nothing selected is lost: it will change or it is skipped, with
                # a reason the shared preview has a word for
                assert len(preview.ids) + len(preview.skipped) == 1, action.code
                assert {why for _, why in preview.skipped} <= SKIP_REASONS
                result = run_bulk(ctx, spec, preview.token, key=key)
                done = bool(preview.ids) and result.outcomes[0].outcome == DONE
            except BulkForbidden:
                done = False
            commit()
            assert done == (role in expected[action.code]), (action.code, role, done)
            seen.append((action.code, role, done))
    return seen


def skip_reasons_have_words() -> bool:
    """Every skip reason a preview can give is a word the preview shows."""
    from dotmac_staff_workspace.list_words import WORDS

    return all(f"skip_{why}" in WORDS for why in SKIP_REASONS)
