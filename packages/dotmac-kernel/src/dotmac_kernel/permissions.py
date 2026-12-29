"""Permission catalogue (module control-plane directive, step 3).

A *permission code* (e.g. ``"rbac.audit.read"``) is a module's declaration, on
its manifest's ``permissions``, that an authorization decision EXISTS and that
this module owns it. This module builds the catalogue of those declarations and
is the ONE place that answers "is this permission real, and who may hold it?".

Same shape and same fail-closed posture as
``dotmac_kernel.capabilities.CapabilityCatalogue``, deliberately — the two are
sibling declaration catalogues and differ only in what they gate:

============  ===================================  =========================
Catalogue     Answers                              Consumed by
============  ===================================  =========================
capability    "does this capability exist, and     entitlement grants (WS2),
              is this TENANT entitled to it?"      deployment profiles
permission    "does this permission exist, and     the route guard
              does this ACTOR hold it?"            (``require_permission``)
============  ===================================  =========================

The load-bearing invariant is the capability catalogue's, restated for actors:
**permission codes are declared by manifests and may never be invented anywhere
else.** A guard may only ever *reference* a declared code; two modules declaring
the same code is a conflict, not a merge. `create_app` validates every code
referenced by a mounted route against the catalogue built from the installed
manifests, so a typo'd or orphaned reference stops the boot rather than
surfacing as a mystery 403 on the first request that reaches it.

## Why a spec, not a bare string

A capability declaration is a bare code because the *decision* it feeds lives in
a database (a tenant's grant row). Permission authorization still has no shared
runtime store, so ``default_roles`` remains the compatibility evaluator used by
``authorize_party``. It is not the target product-policy owner:
``permission_provisioning.PermissionPlan`` separately combines module-owned
definitions with assembly-owned role profiles for migration and drift evidence.
The compatibility binding retires only after an adopting product persists that
profile and changes its evaluator under a behavior-equivalence gate.

## Process-active catalogue

`require_permission` runs inside a request and `write_audit_event`'s sibling
registry runs inside a service, so neither can be handed a catalogue as an
argument without threading it through every call site. The catalogue is
therefore installed process-wide by `create_app` (`install_permissions`), the
same way `install_surface_globals` installs the process-static Jinja surface
globals. The default is an EMPTY catalogue: with nothing installed, every code
is undeclared and every guarded route denies — fail closed, never fail open.

Import-safe: pure data over the manifests; no engine, no I/O, no FastAPI.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final

from dotmac_kernel.route_metadata import PERMISSION_CODE_ATTR

if TYPE_CHECKING:  # avoids a runtime cycle: `features` imports this module
    from dotmac_kernel.modules import AnyManifest


# The attribute `dotmac_kernel.deps.require_permission` stamps on the dependency
# callable it returns, carrying the referenced code. `create_app` reads it back
# off every mounted route to prove the reference is declared. Kernel-internal:
# a route declares its permission by CALLING the guard, never by setting this.
class DuplicatePermissionError(ValueError):
    """Two modules declared the same permission code — there is no single owner."""


class UndeclaredPermissionError(KeyError):
    """A permission code was referenced that no installed module declares."""


#: The stored role whose holders have every right, without rows. There is no
#: other "everything": a right added by a later version or module is theirs at
#: once. Only rights the program or an outsider uses are left out.
SUPER_ROLE: Final = "super_administrator"
SUPER_ROLE_NAME: Final = "Super administrator"
#: Audiences that are not staff (`web_surfaces`).
OUTSIDER_AUDIENCES: Final = ("customer", "reseller", "installer", "visitor")
#: Given with a staff account and ending with it.
STAFF_ROLE: Final = "staff"
STAFF_ROLE_NAME: Final = "Staff"


#: A word of a ``PermissionSpec`` that the declaration did not say.
_UNSAID: Final[Any] = object()


LEVELS: Final = ("see", "do", "approve", "set_up", "out", "in")
#: Only endings that can mean nothing else. Who may approve, pay or set up is
#: said by the module, never guessed from a name.
_LEVEL_OF_ENDING: Final = {"read": "see", "export": "out", "import": "in"}


@dataclass(frozen=True)
class PermissionSpec:
    """One permission a module declares it OWNS.

    `code` is the stable identifier a guard references. `default_roles` is the
    code-declared default binding (see the module docstring): the role slugs
    whose holders satisfy the permission during the compatibility window. It
    remains deliberately non-empty until the runtime evaluator consumes the
    product-owned catalogue; an operator-only permission is valid in a
    ``PermissionPlan`` profile, but is not yet expressible through this legacy
    request-time field.

    ``held_by_nobody=True`` is the word for a right no role except Super
    administrator has until somebody gives it: its only default role is the
    right's own code, and it is sensitive, so neither an administrator nor an
    "everything" grant picks it up.

    ``audience`` says whose right it is. A right of an outsider (a customer, a
    reseller, an installer, a website visitor) is no staff right but being one:
    it is the only kind Super administrator does not have.
    """

    code: str
    description: str = ""
    default_roles: Sequence[str] = _UNSAID  # not said: ("admin",)
    # The module's suggestion: an "everything" grant never picks this code up;
    # somebody has to give it by name.
    sensitive: bool = _UNSAID  # not said: False
    #: Rights this one also gives: who may change a kind may also open its page.
    opens: Sequence[str] = ()
    #: Nobody has it until it is given by name.
    held_by_nobody: bool = False
    #: The audience whose right it is.
    audience: str = "staff"
    #: What holding it lets a person do, for role packs. Unsaid: told only by
    #: the last word of the code, and otherwise no level at all, so that no
    #: pack gives it by area (``level_of``).
    level: str = ""
    #: Opens an app or the person's own work. It stays under a suspension, so
    #: that they reach what is their own; every page behind still asks its right.
    #: Only such a right may say it: ``….access``, staff's, not sensitive, giving
    #: no other right, and no record's right to change.
    way_in: bool = False

    @property
    def nobodys(self) -> bool:
        """No role starts with it: said by ``held_by_nobody``, or the older way,
        by naming the right itself as its only start."""
        return self.held_by_nobody or tuple(self.default_roles) == (self.code,)

    @property
    def outsiders(self) -> bool:
        return self.audience in OUTSIDER_AUDIENCES

    def __post_init__(self) -> None:
        object.__setattr__(self, "opens", tuple(self.opens))
        if self.level and self.level not in LEVELS:
            raise ValueError(f"permission {self.code!r}: unknown level {self.level!r}")
        if not self.code:
            raise ValueError("permission spec requires a non-empty `code`")
        roles = self.default_roles
        sensitive = self.sensitive
        if self.held_by_nobody:
            # the same two values are let through, so a copy of the spec is made
            if (roles is not _UNSAID and tuple(roles) != (self.code,)) or (
                sensitive is not _UNSAID and not sensitive
            ):
                raise ValueError(
                    f"permission {self.code!r} is held by nobody: it takes no "
                    "`default_roles` and is always sensitive"
                )
            roles, sensitive = (self.code,), True
        roles = ("admin",) if roles is _UNSAID else tuple(roles)
        object.__setattr__(
            self, "sensitive", False if sensitive is _UNSAID else sensitive
        )
        if not roles:
            raise ValueError(
                f"permission {self.code!r} declares no `default_roles` — a "
                "permission no role can hold makes its routes unreachable"
            )
        object.__setattr__(self, "default_roles", roles)
        if self.way_in and (
            not self.code.endswith(".access")
            or self.audience != "staff"
            or self.sensitive
            or self.opens
            or self.held_by_nobody
            or self.level not in ("", "see")
        ):
            raise ValueError(
                f"permission {self.code!r} may not say `way_in`: only a right that "
                "opens an app or a person's own work does (`….access`, staff's, "
                "not sensitive, opening no other right)"
            )


class PermissionCatalogue:
    """The immutable set of permission codes declared across a set of modules.

    Build it once from the installed manifests (`from_manifests`); then ask it
    whether a referenced code is real (`is_declared`/`require`), what it binds
    to (`spec`), and who owns it (`owner`). Construction fails closed on a
    duplicate declaration.
    """

    __slots__ = (
        "_job_acts_for",
        "_job_person",
        "_job_rights",
        "_openers",
        "_owner_by_code",
        "_spec_by_code",
        "_start_roles",
    )

    def __init__(
        self,
        declarations: Iterable[tuple[str, PermissionSpec]],
        job_rights: Iterable[tuple[str, Iterable[str]]] = (),
        job_acts_for: Iterable[tuple[str, str]] = (),
        job_person: Iterable[tuple[str, str]] = (),
    ) -> None:
        """`declarations` is (owning module code, spec) pairs. Construction IS
        validation: a code declared by two different modules raises here."""
        owner_by_code: dict[str, str] = {}
        spec_by_code: dict[str, PermissionSpec] = {}
        for owner, spec in declarations:
            existing = owner_by_code.get(spec.code)
            if existing is not None and existing != owner:
                raise DuplicatePermissionError(
                    f"permission {spec.code!r} declared by both {existing!r} and "
                    f"{owner!r} — a permission code has one owning module"
                )
            owner_by_code[spec.code] = owner
            spec_by_code[spec.code] = spec
        # Before "opens" adds roles: what a new role of that name takes.
        self._start_roles = {
            code: tuple(spec.default_roles) for code, spec in spec_by_code.items()
        }
        openers: dict[str, set[str]] = {}
        for code, spec in list(spec_by_code.items()):
            for target in spec.opens:
                opened = spec_by_code.get(target)
                if opened is None or owner_by_code[target] != owner_by_code[code]:
                    raise UndeclaredPermissionError(
                        f"{code!r} opens {target!r}, which its module does not declare"
                    )
                if spec.sensitive or opened.sensitive or opened.opens:
                    raise ValueError(
                        f"{code!r} may not open {target!r}: neither is sensitive, "
                        "and an opened right opens nothing"
                    )
                openers.setdefault(target, set()).add(code)
                held = dict.fromkeys((*opened.default_roles, *spec.default_roles))
                spec_by_code[target] = replace(opened, default_roles=tuple(held))
        self._openers = {code: tuple(sorted(by)) for code, by in openers.items()}
        self._owner_by_code = owner_by_code
        self._spec_by_code = spec_by_code
        self._job_rights = {name: frozenset(codes) for name, codes in job_rights}
        self._job_acts_for = dict(job_acts_for)
        self._job_person = dict(job_person)
        for name, codes in self._job_rights.items():
            if unknown := sorted(codes - set(spec_by_code)):
                raise UndeclaredPermissionError(
                    f"job {name!r} names undeclared permissions: {unknown}"
                )

    @classmethod
    def from_manifests(
        cls,
        manifests: Iterable[AnyManifest],
        kernel: Iterable[PermissionSpec] = (),
    ) -> PermissionCatalogue:
        """``kernel`` are the rights of the kernel's own record kinds."""
        installed = tuple(manifests)
        named: dict[str, set[tuple[frozenset[str], str, str]]] = {}
        for manifest in installed:
            for work in (
                *getattr(manifest, "jobs", ()),
                *getattr(manifest, "tasks", ()),
            ):
                name = f"{manifest.name}.{work.code}"
                rights = frozenset(work.permissions)
                said = (rights, work.acts_for, work.stored_person)
                named.setdefault(name, set()).add(said)
        if twice := sorted(name for name, rights in named.items() if len(rights) > 1):
            raise DuplicatePermissionError(
                "a job and a task share a name and differ in their rights: "
                f"{', '.join(twice)}; a run is known by its name alone"
            )
        return cls(
            (
                *(("kernel", spec) for spec in kernel),
                *(
                    (manifest.name, spec)
                    for manifest in installed
                    for spec in manifest.permissions
                ),
            ),
            (
                (f"{manifest.name}.{work.code}", work.permissions)
                for manifest in installed
                for work in (
                    *getattr(manifest, "jobs", ()),
                    *getattr(manifest, "tasks", ()),
                )
                if work.permissions
            ),
            (
                (f"{manifest.name}.{work.code}", work.acts_for)
                for manifest in installed
                for work in (
                    *getattr(manifest, "jobs", ()),
                    *getattr(manifest, "tasks", ()),
                )
                if work.acts_for
            ),
            (
                (f"{manifest.name}.{work.code}", work.stored_person)
                for manifest in installed
                for work in (
                    *getattr(manifest, "jobs", ()),
                    *getattr(manifest, "tasks", ()),
                )
                if work.stored_person
            ),
        )

    def start_codes(self, role: str) -> frozenset[str]:
        """The rights a role named ``role`` starts with. A right that another
        one opens is not listed for the opener's roles: holding the opener gives
        it."""
        return frozenset(
            code
            for code, roles in self._start_roles.items()
            # an outsider's right starts only with the role of its own name
            if role in roles
            and (code == role or not self._spec_by_code[code].outsiders)
        )

    def declared_role_slugs(self) -> frozenset[str]:
        """Every role name some right starts with: names no company may take."""
        return frozenset(r for roles in self._start_roles.values() for r in roles)

    def job_rights(self, name: str) -> frozenset[str]:
        """What the job or task named ``module.code`` declares it acts with."""
        return self._job_rights.get(name, frozenset())

    def jobs_holding(self, code: str) -> tuple[str, ...]:
        """The jobs and tasks, as ``module.code``, that act with right ``code``."""
        return tuple(sorted(n for n, held in self._job_rights.items() if code in held))

    def job_acts_for(self, name: str) -> str:
        """Whose person the job or task ``name`` may act as; empty: nobody's."""
        return self._job_acts_for.get(name, "")

    def job_person_column(self, name: str) -> str:
        """The column naming the person ``name`` acts for, where it is stored."""
        return self._job_person.get(name, "")

    def openers(self, code: str) -> tuple[str, ...]:
        """The rights whose holder also holds ``code``."""
        return self._openers.get(code, ())

    def is_declared(self, code: str) -> bool:
        """True iff some installed module declares `code`."""
        return code in self._spec_by_code

    def require(self, code: str) -> PermissionSpec:
        """The declared spec for `code`, or raise `UndeclaredPermissionError`.

        Use at the boundary where a reference (a route guard, a grant) names a
        code — the return value is what the caller then decides against, so a
        caller cannot accidentally check declaredness and then read a default.
        """
        try:
            return self._spec_by_code[code]
        except KeyError as exc:
            raise UndeclaredPermissionError(
                f"permission code {code!r} is not declared by any installed module"
            ) from exc

    def spec(self, code: str) -> PermissionSpec | None:
        """The declared spec for `code`, or None if undeclared."""
        return self._spec_by_code.get(code)

    def owner(self, code: str) -> str | None:
        """The module that declares `code`, or None if undeclared."""
        return self._owner_by_code.get(code)

    def codes(self) -> frozenset[str]:
        """Every declared permission code."""
        return frozenset(self._spec_by_code)


# The process-active catalogue. EMPTY by default: nothing declared, so every
# referenced code is undeclared and every guarded route denies (see the module
# docstring's fail-closed note). `create_app` installs the real one.
#
# DELIBERATELY ASYMMETRIC with `audit_actions`, which raises
# `AuditActionsNotInstalledError` instead of defaulting to empty. The difference
# is what the default DOES: an uninstalled permission catalogue denies, which is
# the safe answer for an authorization check, so defaulting to empty is correct
# here. An uninstalled audit registry would instead reject every write inside
# the caller's transaction — turning a wiring mistake into a failed business
# operation — so that seam must be able to say "never installed" out loud.
_EMPTY_CATALOGUE: Final[PermissionCatalogue] = PermissionCatalogue(())
_active_catalogue: PermissionCatalogue = _EMPTY_CATALOGUE


def install_permissions(catalogue: PermissionCatalogue) -> None:
    """Install the process-active permission catalogue.

    Called by `create_app` with the catalogue built from the INSTALLED module
    set (not the enabled subset — a disabled module's permissions stay declared,
    so disabling a module never turns a real code into an undeclared one). A
    consumer that builds an app by hand (a unit test mounting a router on a bare
    `FastAPI()`) must call this itself, exactly as it must call
    `install_surface_globals`.
    """
    global _active_catalogue
    _active_catalogue = catalogue


def active_permissions() -> PermissionCatalogue:
    """The process-active catalogue — empty (deny-everything) until installed."""
    return _active_catalogue


__all__ = [
    "PERMISSION_CODE_ATTR",
    "OUTSIDER_AUDIENCES",
    "STAFF_ROLE",
    "STAFF_ROLE_NAME",
    "SUPER_ROLE",
    "SUPER_ROLE_NAME",
    "DuplicatePermissionError",
    "PermissionCatalogue",
    "PermissionSpec",
    "UndeclaredPermissionError",
    "active_permissions",
    "install_permissions",
]


def level_of(spec: PermissionSpec) -> str:
    """The level of a right; empty when nobody has said it."""
    if spec.level:
        return spec.level
    ending = spec.code.replace(":", ".").rsplit(".", 1)[-1]
    return _LEVEL_OF_ENDING.get(ending, "")
