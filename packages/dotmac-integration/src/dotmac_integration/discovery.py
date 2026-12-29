"""Package-metadata discovery — the module never imports a connector by name.

ADR-0024 § 7: "the control plane contains no fixed provider enum, import list or
``if provider == ...`` branch." That is enforceable only if the set of installed
connectors is read from the environment rather than written in this package, so
discovery walks entry points in the :data:`ENTRY_POINT_GROUP` group and nothing
else.

## What discovery refuses

* **A duplicate ``connector_key``.** Two installed distributions claiming one
  key is ambiguous ownership, and resolving it by load order would make the
  winner depend on which wheel was installed second.
* **An SPI range that excludes this module.** Checked here so an incompatible
  connector is visible at boot, not at the first dispatch.
* **A malformed manifest.** Refused before any of its values are trusted.
* **A mode declaration the plugin does not keep** — in both directions, and
  including the SHAPE of what each declared mode's factory hands back. See
  :func:`dotmac_integration.spi.verify_plugin_modes`; the rule lives there
  because the conformance kit runs the same function, so an author's suite and
  this boot check cannot drift apart.

A refused connector is never offered and never silent: it is listed in
:attr:`ConnectorRegistry.faults` with its reason, shown on the Connections page
and logged, and the other connectors work. Two distributions claiming one key
are both refused. ``strict`` raises instead, for an author checking their own
connector (the conformance kit).

## Loading is separate from RUNNING

:func:`discover` resolves each entry point to a :class:`ConnectorPlugin`, reads
its manifest, and calls each declared mode's handler factory to check what comes
back. A factory is an in-process lookup that returns a callable; it materializes
no secrets and contacts no provider, so a connector is still fully inspected —
and refused — before any of its call paths execute. That ordering is the point:
a connector that fails its SPI check must never have reached a provider from
this process.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Final

from dotmac_integration.secret_refs import names_secret
from dotmac_integration.spi import (
    CURRENT_SPI_VERSION,
    ConnectorManifest,
    ConnectorPlugin,
    InvalidManifestError,
    SpiVersion,
    verify_plugin_modes,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "ConnectorFault",
    "ConnectorRegistry",
    "DuplicateConnectorError",
    "discover",
]

#: The one group a connector distribution registers itself in. Named after the
#: distribution rather than the module so a reader grepping their own
#: `pyproject.toml` finds the contract.
ENTRY_POINT_GROUP: Final[str] = "dotmac_integration.connectors"


class DuplicateConnectorError(ValueError):
    """Two installed distributions claim one `connector_key`."""


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConnectorFault:
    #: The connector's key where it said one, else its entry point's name.
    name: str
    reason: str


def _answers_no_secret(plugin: ConnectorPlugin) -> None:
    declared = getattr(plugin, "answer_fields", None) or {}
    for fields in declared.values():
        if named := sorted(f for f in fields if names_secret(f)):
            raise InvalidManifestError(
                f"connector {plugin.manifest.connector_key!r} declares answer "
                f"field {named[0]!r}, which names a secret; a secret is never "
                "an answer"
            )


@dataclass(frozen=True, slots=True)
class ConnectorRegistry:
    """The validated set of installed connector PLUGINS.

    Plugins, not bare manifests: the module has to DO something with a connector
    — start the right workers, validate a connection, call a handler — and
    metadata alone cannot run anything.

    Construction is validation, like `NamespaceRegistry`: a registry that exists
    is one whose members have distinct keys and admit the running SPI.
    """

    plugins: tuple[ConnectorPlugin, ...]
    faults: tuple[ConnectorFault, ...] = ()

    def __post_init__(self) -> None:
        seen: dict[str, str] = {}
        for plugin in self.plugins:
            manifest = plugin.manifest
            previous = seen.get(manifest.connector_key)
            if previous is not None:
                raise DuplicateConnectorError(
                    f"connector key {manifest.connector_key!r} is claimed by "
                    f"both {previous} and {manifest.version} — one key, one "
                    "distribution. A historical manifest belongs INSIDE the "
                    "distribution that supersedes it, not beside it"
                )
            seen[manifest.connector_key] = manifest.version
            _answers_no_secret(plugin)

    @property
    def manifests(self) -> tuple[ConnectorManifest, ...]:
        return tuple(plugin.manifest for plugin in self.plugins)

    def plugin(self, connector_key: str) -> ConnectorPlugin:
        for plugin in self.plugins:
            if plugin.manifest.connector_key == connector_key:
                return plugin
        for fault in self.faults:
            if fault.name == connector_key:
                raise InvalidManifestError(
                    f"connector {connector_key!r} is faulty: {fault.reason}"
                )
        raise InvalidManifestError(
            f"no installed connector declares key {connector_key!r}; installed: "
            f"{sorted(p.manifest.connector_key for p in self.plugins)}"
        )

    def get(self, connector_key: str) -> ConnectorManifest:
        """The plugin's CURRENT manifest."""
        return self.plugin(connector_key).manifest

    def require_compatible(
        self, connector_key: str, *, spi_version: SpiVersion = CURRENT_SPI_VERSION
    ) -> ConnectorManifest:
        """The startup/activation re-check.

        Discovery already refused an incompatible range, but a distribution can
        be installed after discovery ran and a binding activated long after
        startup — so the check is repeated wherever a decision depends on it.
        """
        manifest = self.get(connector_key)
        manifest.spi_range.require(spi_version)
        return manifest

    @property
    def keys(self) -> frozenset[str]:
        return frozenset(p.manifest.connector_key for p in self.plugins)


def _load(point: EntryPoint) -> ConnectorPlugin:
    """Resolve ONE entry point to a plugin.

    A factory is accepted so a distribution can defer building its plugin, but
    the result must satisfy `ConnectorPlugin` — resolving to a bare manifest is
    refused, because a registry of metadata cannot run a connector.
    """
    plugin = point.load()
    if callable(plugin) and not isinstance(plugin, ConnectorPlugin):
        plugin = plugin()
    if isinstance(plugin, ConnectorManifest):
        raise InvalidManifestError(
            f"entry point {point.name!r} resolved to a ConnectorManifest. The "
            "SPI expects a ConnectorPlugin: the module must be able to call a "
            "handler, not only read metadata"
        )
    if not isinstance(plugin, ConnectorPlugin):
        raise InvalidManifestError(
            f"entry point {point.name!r} resolved to {type(plugin).__name__}, "
            "which does not satisfy the ConnectorPlugin protocol"
        )
    return plugin


def discover(
    *,
    spi_version: SpiVersion = CURRENT_SPI_VERSION,
    points: Iterable[EntryPoint] | None = None,
    strict: bool = False,
) -> ConnectorRegistry:
    """Read installed connectors from package metadata and validate each.

    :param points: injected in tests and by the conformance kit. Production
        callers pass nothing and get the real environment.
    :param strict: raise on the first faulty connector instead of listing it.
    """
    found = list(
        points if points is not None else entry_points(group=ENTRY_POINT_GROUP)
    )
    plugins: list[ConnectorPlugin] = []
    faults: list[ConnectorFault] = []
    for point in found:
        name = point.name
        try:
            plugin = _load(point)
            name = plugin.manifest.connector_key
            # Refuse here as well as at activation: an incompatible connector
            # should be visible at boot rather than at the first dispatch.
            plugin.manifest.spi_range.require(spi_version)
            # The SPI range says which contract the plugin was built against,
            # this says whether it actually keeps it.
            verify_plugin_modes(plugin)
            _answers_no_secret(plugin)
        except Exception as exc:
            if strict:
                raise
            faults.append(ConnectorFault(name, _reason(exc)))
        else:
            plugins.append(plugin)
    if not strict:
        claims = Counter(p.manifest.connector_key for p in plugins)
        twice = {key for key, count in claims.items() if count > 1}
        faults += [
            ConnectorFault(key, "two installed distributions claim this key")
            for key in sorted(twice)
        ]
        plugins = [p for p in plugins if p.manifest.connector_key not in twice]
    for fault in faults:
        logger.error("connector %s is faulty: %s", fault.name, fault.reason)
    return ConnectorRegistry(tuple(plugins), tuple(faults))


def _reason(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]
