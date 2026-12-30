"""Audit-action registry (module control-plane directive, step 3).

An *audit action* (e.g. ``"role.grant"``) is a module's declaration, on its
manifest's ``audit_actions``, that a named auditable event EXISTS and that this
module owns it. Kernel-owned actions are declared by a private `FeatureManifest`
here and composed with installed manifests by
`AuditActionRegistry.from_manifests`; manifests cannot redeclare them, even under
the name "kernel". This module builds the registry
of those declarations and is the ONE place that answers "is this action real?".
A declaration describes vocabulary only; it grants no import authority.

Same shape and same fail-closed posture as
``dotmac_kernel.capabilities.CapabilityCatalogue`` and
``dotmac_kernel.permissions.PermissionCatalogue``. An action is a bare code, not
a spec: unlike a permission there is no binding to carry — the audit trail
records what happened, it decides nothing.

**Why this is validated at all.** `audit_events.action` is a free-text column,
so before this registry any typo (`"role.grant"` vs `"role.granted"`) silently
produced a second, near-identical action nobody would ever query for — and an
audit trail that is missing events you believe you are reading is worse than one
that is obviously empty. `dotmac_kernel.audit.write_audit_event` now calls
`active_audit_actions().require(action)` before it writes, so an undeclared
action fails loudly at the write instead of quietly polluting the trail.

Process-active registry, installed by `create_app` — see
`dotmac_kernel.permissions`' module docstring for why a process-wide install
rather than a threaded-through argument.

**Not installed is not the same as installed-and-empty.** Unlike the permission
catalogue, this registry has no empty default: `active_audit_actions()` raises
`AuditActionsNotInstalledError` until something installs one. The asymmetry is
deliberate and is about what each default DOES — an uninstalled permission
catalogue denies, which is the safe answer for an authorization check, whereas
an uninstalled audit registry would reject every write inside the caller's
transaction and turn a wiring mistake into a failed business operation. See the
comment above the sentinel below.

Import-safe: pure data over Kernel declarations and manifests; no engine, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # avoids a runtime cycle: `features` imports this module
    from dotmac_kernel.modules import AnyManifest


class DuplicateAuditActionError(ValueError):
    """Conflicting owners or a manifest redeclared a reserved Kernel action."""


class UndeclaredAuditActionError(KeyError):
    """An audit action was written that the installed registry does not declare."""


class AuditActionRegistry:
    """The immutable set of audit actions and their owners.

    Compose Kernel declarations with installed manifests (`from_manifests`);
    explicit construction uses only the supplied declarations, including none.
    Then ask whether an action being written is real (`is_declared`/`require`)
    and who
    owns it (`owner`). Conflicting owners fail closed; manifest composition
    also refuses every redeclaration of a reserved Kernel action.
    """

    __slots__ = ("_owner_by_action",)

    def __init__(self, declarations: Iterable[tuple[str, str]]) -> None:
        """`declarations` is (owning module code, action) pairs. Construction IS
        validation: an action declared by two different modules raises here."""
        owner_by_action: dict[str, str] = {}
        for owner, action in declarations:
            existing = owner_by_action.get(action)
            if existing is not None and existing != owner:
                raise DuplicateAuditActionError(
                    f"audit action {action!r} declared by both {existing!r} and "
                    f"{owner!r} — an audit action has one owning module"
                )
            owner_by_action[action] = owner
        self._owner_by_action = owner_by_action

    @classmethod
    def from_manifests(cls, manifests: Iterable[AnyManifest]) -> AuditActionRegistry:
        """Compose Kernel-owned actions and the installed manifests.

        Empty manifests still declare Kernel actions. Every manifest declaration
        of a reserved Kernel action is refused, including one named "kernel".
        """

        # Import and construct only at composition time: audit_actions is loaded
        # early by the package, while FeatureManifest owns the declaration type.
        # This declares vocabulary without installing a synthetic Kernel module.
        from dotmac_kernel.features import FeatureManifest

        kernel_manifest = FeatureManifest(
            name="kernel",
            audit_actions=(
                # `dotmac_kernel.list_export.EXPORT_ACTION`
                "list.export",
                # `dotmac_kernel.rates`, another rate than the company's
                "rate.used",
                "identity.history_imported",
                "credential.password.assigned",
                "communication.dispatch.requeued",
                "communication.dispatch.outcome_unknown",
                "kernel.ask.left_out",
                "kernel.events.decided",
                "kernel.events.retention_set",
                "kernel.health.marked",
                "kernel.address.set",
                "kernel.modules.chosen",
                # `dotmac_kernel.removal`, from the command line
                "kernel.modules.taken_off",
                "kernel.modules.turned_on",
                # the Modules page: what was asked of one that was off, and
                # what was closed because it stays off
                "kernel.modules.answered",
                "kernel.modules.waiting_closed",
                # `dotmac_kernel.record_follow_ups.NOT_DONE`
                "record.follow_up_not_done",
                # `dotmac_kernel.audit_record.RECORD_ACTIONS`
                "record.created",
                "record.changed",
                "record.deleted",
                "record.migrated",
                "app_key.secrets_written",
                "app_key.lost_reset",
                "app_key.restore_confirmed",
                "app_key.restore_settled",
                # `dotmac_kernel.list_action.ACTION_EVENT`
                "list.action",
                # `sessions`, `access_holds`, `one_time_links`, `second_factor`
                "session.ended",
                "session.token_reused",
                "access.role_right_given",
                "access.role_right_taken",
                "access.super_administrator_named",
                "access.staff_given",
                "access.staff_taken",
                # `role_pack.apply`
                "access.role_pack_applied",
                "access.hold_placed",
                "access.hold_lifted",
                "one_time_link.issued",
                "one_time_link.used",
                # `access_links`
                "access_link.made",
                "access_link.ended",
                "access_link.code_sent",
                "access_link.code_refused",
                "access_link.used",
                "access_link.opened",
                "access_link.acted",
                "access_link.file_read",
                "second_step.enrolled",
                "second_step.reset",
                "second_step.recovery_used",
                "second_step.device_remembered",
                "second_step.code_issued",
                "second_step.rule_changed",
                "portal.invited",
                "portal.address_asked",
                "portal.address_change_asked",
                "portal.question_taken_back",
                "portal.address_changed",
                "portal.withdrawn",
                "portal.signed_in",
            ),
        )

        def declarations() -> Iterable[tuple[str, str]]:
            for action in kernel_manifest.audit_actions:
                yield kernel_manifest.name, action
            for manifest in manifests:
                for action in manifest.audit_actions:
                    if action in kernel_manifest.audit_actions:
                        raise DuplicateAuditActionError(
                            f"audit action {action!r} declared by manifest "
                            f"{manifest.name!r} is reserved to Kernel — "
                            "remove it from the manifest; Kernel declares it"
                        )
                    yield manifest.name, action

        return cls(declarations())

    def is_declared(self, action: str) -> bool:
        """True iff the installed registry declares `action`."""
        return action in self._owner_by_action

    def require(self, action: str) -> None:
        """Raise `UndeclaredAuditActionError` unless `action` is declared."""
        if action not in self._owner_by_action:
            raise UndeclaredAuditActionError(
                f"audit action {action!r} is not declared by the installed "
                "registry — compose Kernel declarations with `from_manifests`; "
                "declare module-owned actions on the writing module's manifest "
                "(`audit_actions=(...)`) rather than inventing it at the "
                "write site"
            )

    def owner(self, action: str) -> str | None:
        """The declaring owner (Kernel or module), or None if undeclared."""
        return self._owner_by_action.get(action)

    def actions(self) -> frozenset[str]:
        """Every declared audit action."""
        return frozenset(self._owner_by_action)


# NOT INSTALLED is a distinct state from INSTALLED-AND-EMPTY, and conflating the
# two is a real trap. A process that never installs a registry — a worker, a
# Celery task, a CLI, a migration helper, anything that does not build an app —
# would otherwise be told that its perfectly well-declared action "is not
# declared by the installed registry", sending the reader to the wrong file
# entirely. The sentinel below keeps the two answerable separately.
_active_registry: AuditActionRegistry | None = None


class AuditActionsNotInstalledError(RuntimeError):
    """No audit-action registry was installed in this process.

    A CONFIGURATION error, not a declaration error: the vocabulary was never
    loaded, so nothing can be validated against it.
    """


def install_audit_actions(registry: AuditActionRegistry) -> None:
    """Install the process-active audit-action registry.

    Called by `create_app` with Kernel declarations composed with the INSTALLED
    module set (not the enabled subset — a disabled module's actions stay declared, so a
    still-running writer never trips on a deployment toggle). A consumer that
    builds an app by hand must call this itself, exactly as it must call
    `install_surface_globals` / `install_permissions`.

    Installing an EMPTY registry is legitimate and deliberately distinct from
    not installing one: it means "this deployment declares no audit actions",
    and every write is then correctly rejected as undeclared.
    """
    global _active_registry
    _active_registry = registry


def active_audit_actions() -> AuditActionRegistry:
    """The process-active registry.

    Raises `AuditActionsNotInstalledError` when none was installed — see the
    comment above the sentinel for why that is not the same as an empty one.
    """
    if _active_registry is None:
        raise AuditActionsNotInstalledError(
            "no audit-action registry is installed in this process, so no "
            "action can be validated. `create_app` installs one; a worker, "
            "task, CLI or test that builds no app must call "
            "`install_audit_actions(AuditActionRegistry.from_manifests(...))` "
            "itself. This is a wiring problem, not an undeclared action."
        )
    return _active_registry


__all__ = [
    "AuditActionRegistry",
    "AuditActionsNotInstalledError",
    "DuplicateAuditActionError",
    "UndeclaredAuditActionError",
    "active_audit_actions",
    "install_audit_actions",
]
