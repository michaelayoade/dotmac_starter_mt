"""What the Modules page says about connections between modules, from the
manifests alone (`modules.LinkRef`, `contributions.ExtensionPoint`)."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from dotmac_kernel.contributions import Absence, ContributionRegistry
from dotmac_kernel.modules import ModuleManifest

_GONE = {
    Absence.REFUSED: "{owner} refuses what needs {code} ({point})",
    Absence.STILL_ASKED: "{owner} still asks {code} while it is off ({point})",
    Absence.LEFT_OUT: "{owner} leaves out what {code} told it ({point})",
}


def switching_off(
    registry: ContributionRegistry,
    manifests: Sequence[ModuleManifest],
    going: Collection[str],
    off: Collection[str],
) -> dict[str, list[str]]:
    """For each module about to go off: the links that stop with it, and what
    each point it alone gave to then means. ``off`` includes ``going``."""
    before, after = set(off) - set(going), set(off)
    found: dict[str, list[str]] = {}
    for code in sorted(going):
        found[code] = [
            f"Stops {link.code}, which connects {', '.join(link.joins)}"
            for link in manifests
            if code in link.joins and not set(link.joins) & before
        ]
    for point in registry.points():
        owner = point.name.partition(".")[0]
        if point.absent is None or owner in after:
            continue
        if not registry.running_entries(point.name, before) or registry.running_entries(
            point.name, after
        ):
            continue
        for code in sorted(going):
            # Without this one going, somebody would still give.
            if registry.running_entries(point.name, after - {code}):
                found[code].append(
                    _GONE[point.absent].format(owner=owner, code=code, point=point.name)
                )
    return found


def switching_on(
    manifests: Sequence[ModuleManifest], coming: Collection[str], off: Collection[str]
) -> list[tuple[str, list[str]]]:
    """For each module about to come back, the links that start with it, and
    the setting each of them still asks before it sends, lets in or books."""
    found = []
    for code in sorted(coming):
        lines = []
        for link in manifests:
            if code not in link.joins or set(link.joins) & set(off):
                continue
            said = f"Starts {link.code}, which connects {', '.join(link.joins)}"
            if link.switch is not None:
                setting = link.switch
                said += (
                    f"; it {', '.join(link.effects).replace('_', ' ')} only while "
                    f"the setting '{setting.label or setting.key}' is on"
                )
            lines.append(said)
        if lines:
            found.append((code, lines))
    return found


__all__ = ["switching_off", "switching_on"]
