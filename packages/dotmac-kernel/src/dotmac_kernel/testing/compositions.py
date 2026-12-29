"""Which sets of modules to put together, computed from what is declared.

``kernel``: the modules that stay on and the host's own. ``alone``: each module with
what it needs. ``pair``: every two modules that have a relationship, with only
what the two need. ``triple``: sets chosen with a reason. ``configuration``: a
named list of modules somebody would install, which must load without the
others. ``absent``: a module
not installed. ``off``: installed and switched off. ``again``: switched off and
on again. ``application``: a product's own set. ``all``: everything.

No module or relationship is typed here: one that is added brings its own sets.
A set that can't be made stays in the answer with its ``reason``, so a gap is
seen. Modules that stay on are part of every set, so a need on one of them
does not show.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

KERNEL: Final = "kernel"
ALONE: Final = "alone"
PAIR: Final = "pair"
TRIPLE: Final = "triple"
CONFIGURATION: Final = "configuration"
ABSENT: Final = "absent"
OFF: Final = "off"
AGAIN: Final = "again"
APPLICATION: Final = "application"
ALL: Final = "all"
#: Before the reason of a set with something left out that can't be left out:
#: the set does not apply, which is no gap.
STAYS_ON: Final = "stays on: "
KINDS: Final = (
    KERNEL,
    ALONE,
    PAIR,
    TRIPLE,
    CONFIGURATION,
    ABSENT,
    OFF,
    AGAIN,
    APPLICATION,
    ALL,
)


@dataclass(frozen=True, slots=True)
class Triple:
    """A set worth its own case, and why the pairs don't cover it."""

    modules: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class Composition:
    """One set. ``modules`` run; ``off`` are installed and switched off;
    ``absent`` are not installed; ``focus`` are the ones this set is about (for
    a set with something left out: those that have a relationship with it);
    ``reason`` says why it can't be made."""

    name: str
    kind: str
    modules: tuple[str, ...]
    off: tuple[str, ...] = ()
    absent: tuple[str, ...] = ()
    reason: str = ""
    focus: tuple[str, ...] = ()


def _needs(manifest: Any) -> tuple[str, ...]:
    """A link that is listed as a module needs what it joins."""
    return (
        *getattr(manifest, "dependencies", ()),
        *getattr(manifest, "tenant_dependencies", ()),
        *getattr(manifest, "joins", ()),
    )


def closure(manifests: Mapping[str, Any], *codes: str) -> tuple[str, ...]:
    """``codes`` with everything they need, and what that needs."""
    found: set[str] = set()
    waiting = list(codes)
    while waiting:
        current = waiting.pop()
        if current not in found and current in manifests:
            found.add(current)
            waiting.extend(_needs(manifests[current]))
    return tuple(sorted(found))


def base(manifests: Mapping[str, Any], host: Iterable[str] = ()) -> tuple[str, ...]:
    """What every installation runs: the modules that stay on and the host's
    own, with their needs."""
    return closure(
        manifests,
        *(c for c, m in manifests.items() if getattr(m, "stays_on", "")),
        *host,
    )


def with_dependents(manifests: Mapping[str, Any], code: str) -> tuple[str, ...]:
    """``code`` and every module that cannot run without it."""
    gone = {code}
    while more := {
        name
        for name, manifest in manifests.items()
        if name not in gone and gone & set(_needs(manifest))
    }:
        gone |= more
    return tuple(sorted(gone))


def switched_off(manifests: Mapping[str, Any], code: str) -> tuple[str, ...]:
    """``code`` with every module that cannot run without it; empty where one of
    those always stays on."""
    off = with_dependents(manifests, code)
    if any(getattr(manifests[name], "stays_on", "") for name in off):
        return ()
    return off


def pairs(
    manifests: Mapping[str, Any], relationships: Iterable[Any]
) -> tuple[tuple[str, str], ...]:
    """Every two modules with a relationship: one in the register, or a partner
    one declares in ``works_with``."""
    found = {(r.module, r.target_module) for r in relationships}
    found |= {
        (code, other)
        for code, manifest in manifests.items()
        for other in getattr(manifest, "works_with", ())
    }
    return tuple(
        sorted(
            {
                (a, b) if a < b else (b, a)
                for a, b in found
                if a != b and a in manifests and b in manifests
            }
        )
    )


def does_not_apply(case: Composition) -> bool:
    """A module that always stays on is never off or absent."""
    return case.reason.startswith(STAYS_ON)


def compositions(
    manifests: Mapping[str, Any],
    relationships: Iterable[Any],
    triples: Iterable[Triple] = (),
    applications: Mapping[str, str] | None = None,
    host: Iterable[str] = (),
    connections: Mapping[str, Iterable[str]] | None = None,
    configurations: Mapping[str, Iterable[str]] | None = None,
) -> tuple[Composition, ...]:
    """The sets of these manifests (code to manifest) and their relationships.
    ``applications``: name to why its set can't be made yet. ``host``: the
    application's own modules, part of every set. ``connections``: a module the
    app adds to connect others, to what it connects: it joins every set that
    holds all of that. ``configurations``: name to its modules; ``focus`` is
    that list, so what ``modules`` holds beyond it was pulled in."""
    always = base(manifests, host)
    everything = tuple(sorted(manifests))
    partners = pairs(manifests, relationships)

    def small(name: str, kind: str, *codes: str, reason: str = "") -> Composition:
        unknown = sorted(set(codes) - set(manifests))
        if unknown:
            reason = f"no module {', '.join(unknown)}"
        found = {*always, *closure(manifests, *codes)}
        while more := {
            c
            for c, needs in (connections or {}).items()
            if c not in found
            and c in manifests
            and found.issuperset({*needs, *_needs(manifests[c])})
        }:
            found |= more
        on = tuple(sorted(found))
        focus = tuple(sorted(set(codes) or always))
        return Composition(name, kind, on, reason=reason, focus=focus)

    out = [small("kernel", KERNEL)]
    out += [small(f"alone:{code}", ALONE, code) for code in everything]
    out += [small(f"pair:{a}+{b}", PAIR, a, b) for a, b in partners]
    out += [small(f"triple:{'+'.join(t.modules)}", TRIPLE, *t.modules) for t in triples]
    out += [
        small(f"configuration:{name}", CONFIGURATION, *codes)
        for name, codes in sorted((configurations or {}).items())
    ]
    for code in everything:
        gone = switched_off(manifests, code)
        if not gone:
            held = sorted(
                name
                for name in with_dependents(manifests, code)
                if getattr(manifests[name], "stays_on", "")
            )
            why = STAYS_ON + ", ".join(held)
            out += [
                Composition(f"{kind}:{code}", kind, everything, reason=why)
                for kind in (ABSENT, OFF, AGAIN)
            ]
            continue
        on = tuple(sorted(set(manifests) - set(gone)))
        left = set(gone)
        near = tuple(
            sorted({x for a, b in partners for x in (a, b) if {a, b} & left} - left)
        )
        out += [
            Composition(f"absent:{code}", ABSENT, on, absent=gone, focus=near),
            Composition(f"off:{code}", OFF, on, off=gone, focus=near),
            Composition(f"again:{code}", AGAIN, everything, off=gone, focus=near),
        ]
    out += [
        Composition(f"application:{name}", APPLICATION, (), reason=why)
        for name, why in sorted((applications or {}).items())
    ]
    out.append(Composition("all", ALL, everything, focus=everything))
    return tuple(out)


__all__ = [
    "ABSENT",
    "AGAIN",
    "ALL",
    "ALONE",
    "APPLICATION",
    "CONFIGURATION",
    "KERNEL",
    "KINDS",
    "OFF",
    "PAIR",
    "STAYS_ON",
    "TRIPLE",
    "Composition",
    "Triple",
    "base",
    "closure",
    "compositions",
    "does_not_apply",
    "pairs",
    "switched_off",
    "with_dependents",
]
