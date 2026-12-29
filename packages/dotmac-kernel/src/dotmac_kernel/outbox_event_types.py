"""Manifest-owned routing vocabulary for durable outbox events.

An outbox event type is owned by the module that consumes that event. The
backing outbox column remains plain text, while this registry makes typos and
owner collisions fail at the producing boundary. It deliberately does not
decide delivery, retry, or any business consequence.
"""

from __future__ import annotations

from collections.abc import Iterable, Set
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from dotmac_kernel.jobs import TaskSpec
    from dotmac_kernel.modules import AnyManifest


#: Types the kernel itself emits. No module manifest owns them, so they are not
#: in the registry (a product may already declare one for itself).
KERNEL_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {"delivery.dispatch.v1", "settings.changed"}
)


class DuplicateOutboxEventTypeError(ValueError):
    """Two modules declared one routing code, so it has no single owner."""


class UndeclaredOutboxEventTypeError(KeyError):
    """A producer referenced a routing code no installed module declares."""


class OutboxEventTypesNotInstalledError(RuntimeError):
    """The process never installed its manifest-derived routing vocabulary."""


class OutboxEventTypeRegistry:
    """Immutable owner map for outbox event types declared by manifests."""

    __slots__ = ("_claimed", "_owner_by_event_type", "_owner_by_prefix", "_tasks")

    def __init__(
        self,
        declarations: Iterable[tuple[str, str]],
        claimed: Iterable[str] = (),
        claimed_prefixes: Iterable[tuple[str, str]] = (),
        tasks: Iterable[tuple[str, TaskSpec]] = (),
    ) -> None:
        owner_by_event_type: dict[str, str] = {}
        for owner, event_type in declarations:
            if not event_type:
                raise ValueError("outbox event type declarations must be non-empty")
            existing = owner_by_event_type.get(event_type)
            if existing is not None and existing != owner:
                raise DuplicateOutboxEventTypeError(
                    f"outbox event type {event_type!r} declared by both "
                    f"{existing!r} and {owner!r} — a routing code has one owner"
                )
            owner_by_event_type[event_type] = owner
        self._owner_by_event_type = owner_by_event_type
        self._claimed = frozenset(claimed)
        owner_by_prefix: dict[str, str] = {}
        for owner, prefix in claimed_prefixes:
            for other, existing in owner_by_prefix.items():
                if existing != owner and (
                    prefix.startswith(other) or other.startswith(prefix)
                ):
                    raise DuplicateOutboxEventTypeError(
                        f"claimed prefixes {other!r} ({existing!r}) and {prefix!r} "
                        f"({owner!r}) overlap"
                    )
            owner_by_prefix[prefix] = owner
        for prefix, owner in owner_by_prefix.items():
            for event_type, declarer in owner_by_event_type.items():
                if event_type.startswith(prefix) and declarer != owner:
                    raise DuplicateOutboxEventTypeError(
                        f"outbox event type {event_type!r} declared by {declarer!r} "
                        f"lies under the prefix {prefix!r} claimed by {owner!r}"
                    )
        self._owner_by_prefix = owner_by_prefix
        self._tasks = {(owner, task.code): task for owner, task in tasks}

    @classmethod
    def from_manifests(
        cls, manifests: Iterable[AnyManifest]
    ) -> OutboxEventTypeRegistry:
        installed = tuple(manifests)
        return cls(
            (
                (manifest.name, event_type)
                for manifest in installed
                for event_type in getattr(manifest, "outbox_event_types", ())
            ),
            claimed=(
                event_type
                for manifest in installed
                for event_type in getattr(manifest, "claimed_event_types", ())
            ),
            claimed_prefixes=(
                (manifest.name, prefix)
                for manifest in installed
                for prefix in getattr(manifest, "claimed_event_prefixes", ())
            ),
            tasks=(
                (manifest.name, task)
                for manifest in installed
                for task in getattr(manifest, "tasks", ())
            ),
        )

    def require(self, event_type: str) -> None:
        if self.owner(event_type) is None:
            raise UndeclaredOutboxEventTypeError(
                f"outbox event type {event_type!r} is not declared by any "
                "installed module — declare it on the consuming module's "
                "manifest (`outbox_event_types=(...)`)"
            )

    def owner(self, event_type: str) -> str | None:
        return self._owner_by_event_type.get(event_type) or self._prefix_owner(
            event_type
        )

    def _prefix_owner(self, event_type: str) -> str | None:
        for prefix, owner in self._owner_by_prefix.items():
            if event_type.startswith(prefix):
                return owner
        return None

    def event_types(self) -> frozenset[str]:
        """Types declared by name. A claimed prefix also declares its family."""
        return frozenset(self._owner_by_event_type)

    def claimed_event_types(self) -> frozenset[str]:
        """Types their owning module consumes with its own claimer."""
        return self._claimed

    def claimed_prefixes(self) -> frozenset[str]:
        return frozenset(self._owner_by_prefix)

    def claimant(self, event_type: str) -> str | None:
        """The module whose own consumer claims `event_type`, if any."""
        if event_type in self._claimed:
            return self._owner_by_event_type.get(event_type)
        return self._prefix_owner(event_type)

    def task(self, module_code: str, task_code: str) -> TaskSpec | None:
        return self._tasks.get((module_code, task_code))


_active_registry: OutboxEventTypeRegistry | None = None


def install_outbox_event_types(registry: OutboxEventTypeRegistry) -> None:
    """Install the process vocabulary built from every installed manifest."""
    global _active_registry
    _active_registry = registry


def active_outbox_event_types() -> OutboxEventTypeRegistry:
    """Return the process vocabulary, refusing an assembly wiring omission."""
    if _active_registry is None:
        raise OutboxEventTypesNotInstalledError(
            "no outbox event-type registry is installed in this process; "
            "create_app installs one, while workers and tests must install "
            "OutboxEventTypeRegistry.from_manifests(...) explicitly"
        )
    return _active_registry


def is_declared_outbox_event_type(event_type: str) -> bool | None:
    """Whether the installed vocabulary (or the kernel) declares `event_type`;
    None when this process installed no vocabulary, so it cannot tell."""
    if event_type in KERNEL_EVENT_TYPES:
        return True
    if _active_registry is None:
        return None
    return _active_registry.owner(event_type) is not None


def unheard_event_types(heard: Set[str]) -> frozenset[str]:
    """Declared types that ``heard`` doesn't cover and no module claims, by type
    or prefix: nothing takes such an event. Empty where this process installed no
    vocabulary; an undeclared type is never among them."""
    if _active_registry is None:
        return frozenset()
    prefixes = tuple(_active_registry.claimed_prefixes())
    left = (
        _active_registry.event_types() - _active_registry.claimed_event_types() - heard
    )
    return frozenset(t for t in left if not t.startswith(prefixes))


__all__ = [
    "unheard_event_types",
    "KERNEL_EVENT_TYPES",
    "is_declared_outbox_event_type",
    "DuplicateOutboxEventTypeError",
    "OutboxEventTypeRegistry",
    "OutboxEventTypesNotInstalledError",
    "UndeclaredOutboxEventTypeError",
    "active_outbox_event_types",
    "install_outbox_event_types",
]
