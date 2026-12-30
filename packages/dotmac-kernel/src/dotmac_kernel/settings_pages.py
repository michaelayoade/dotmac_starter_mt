"""The settings-page contract: a module says what it lets a tenant set.

A module already declares setting domains, specs and permissions. It gains one
field, ``ModuleManifest.settings_pages``: a tuple of ``SettingsPageSpec``. The
settings area (a module, not the kernel) composes every installed module's pages
into one searchable place; the kernel only defines the declaration and refuses an
incoherent one at start-up.

How a field is shown is THREE separate choices, because the classes overlap (a
setting can be conditional AND protected):

``shown``
    ``common`` (first), ``advanced`` (the default; a closed section, open when a
    page has no common field) or ``system`` (read-only: the server refuses to
    write, restore or import it).
``when``
    nothing (the default), ``SettingIs(area, key, value)`` or ``FeatureOn(flag)``.
    Only the module's OWN setting or feature, never a secret and never another
    conditional field. Condition off: the field is not drawn and the server
    refuses to change it, unless the same save turns the condition on.
``read`` / ``manage``
    The field's own permissions, defaulting to the page's. "Protected" never
    means a second approver. ``None`` on a page means the settings area's general
    permission, which the settings area (not the kernel) names.

Start-up checks (``validate_settings_pages``): the group is one of the app's;
each field's area belongs to the declaring module (or is a kernel domain); each
permission is declared; a ``route`` is a page of that module's web surface; no
field is on two pages (or twice on one); a ``when`` names a real, non-secret
setting of the same module that is not itself conditional, or a declared flag.

Pure declarations and checks: the kernel imports no module.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from dotmac_kernel.settings_models import KERNEL_SETTING_DOMAINS, PERSONAL_DOMAIN
from dotmac_kernel.web_surfaces import LocalizedText

if TYPE_CHECKING:
    from dotmac_kernel.flags import FlagCatalogue
    from dotmac_kernel.modules import AnyManifest
    from dotmac_kernel.permissions import PermissionCatalogue
    from dotmac_kernel.wording import WordingRegistry

WIDGETS: Final[frozenset[str]] = frozenset(
    {
        "text",
        "number",
        "switch",
        "choice",
        "searchable_choice",
        "colour",
        "image",
        "value_list",
        "column_chooser",
        "list_of_values",
        "secret",
    }
)
SHOWN: Final[tuple[str, ...]] = ("common", "advanced", "system")

WORDING_AREA: Final[str] = "wording"
_CODE = re.compile(r"^[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*$")


class SettingsPageError(ValueError):
    """A settings page declaration is incoherent."""


@dataclass(frozen=True, slots=True)
class SettingIs:
    """True while the module's own setting ``area/key`` equals ``value``."""

    area: str
    key: str
    value: object


@dataclass(frozen=True, slots=True)
class FeatureOn:
    """True while the declared feature flag ``flag`` is on."""

    flag: str


Condition = SettingIs | FeatureOn


#: Why a registered setting may have no page: it is one person's own choice, or the
#: system's (a machine state or a retired value; read-only wherever it is shown), or
#: a page is owed (the setting can be changed by a person, its screen is not built
#: yet; a shrink-only list in the architecture suite names every such row), or its
#: words are changed on the Words page (`words_page`), which lists every module's.
EXEMPT_REASONS: Final[tuple[str, ...]] = (
    "person_choice",
    "system",
    "page_owed",
    "words_page",
)


@dataclass(frozen=True, slots=True)
class SettingsExempt:
    """A registered setting with no settings page, and the declared reason."""

    area: str
    key: str
    reason: str

    def __post_init__(self) -> None:
        if self.reason not in EXEMPT_REASONS:
            raise SettingsPageError(
                f"{self.area}/{self.key}: reason must be one of {list(EXEMPT_REASONS)}"
            )

    @property
    def ref(self) -> tuple[str, str]:
        return (self.area, self.key)


def undeclared_settings(
    manifests: Iterable[AnyManifest],
    registered: Collection[tuple[str, str]],
    owned: Collection[tuple[str, str]] = (),
) -> list[tuple[str, str]]:
    """Registered settings with neither a page field, a declared reason nor an
    owning command (``owned``: the specs that declare ``owned_by``).
    The `personal` area is one person's choice by definition."""
    manifests = tuple(manifests)
    covered = {
        f.ref
        for m in manifests
        for page in getattr(m, "settings_pages", ())
        for f in page.fields
    } | {e.ref for m in manifests for e in getattr(m, "settings_exempt", ())}
    covered |= set(owned)
    return sorted(
        ref
        for ref in registered
        if ref not in covered and ref[0] != str(PERSONAL_DOMAIN)
    )


#: Most settings one section may hold; a larger one is divided by meaning.
SECTION_MAX: Final[int] = 20


@dataclass(frozen=True, slots=True)
class SettingsSection:
    """A named part of a page's fields, with a declared (renameable) label."""

    code: str
    title: LocalizedText

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise SettingsPageError(f"section code is not stable: {self.code!r}")


@dataclass(frozen=True, slots=True)
class SettingsField:
    area: str
    key: str
    widget: str = "text"
    shown: str = "advanced"
    when: Condition | None = None
    read: str | None = None
    manage: str | None = None
    #: Code of one of the page's declared sections (see ``SettingsPageSpec``).
    section: str | None = None
    #: A check on whoever saves this page: changed with the settings area's own
    #: right.
    guards: bool = False
    #: The acts it checks, each as the rights one person needs together for it
    #: (a second person: the right to type and the right to approve). ``()``: a
    #: working choice, a term for customers or a list. ``None``: not said.
    #: `scripts/nobody_can.py` compares them with the roles.
    checks: tuple[tuple[str, ...], ...] | None = None

    def __post_init__(self) -> None:
        if not self.area or not self.key:
            raise SettingsPageError("a settings field names an area and a key")
        if self.widget not in WIDGETS:
            raise SettingsPageError(
                f"widget {self.widget!r} is not one of {sorted(WIDGETS)}; raw JSON "
                "and date codes are never a widget"
            )
        if self.shown not in SHOWN:
            raise SettingsPageError(f"shown must be one of {list(SHOWN)}")
        if self.when is not None and not isinstance(self.when, SettingIs | FeatureOn):
            raise SettingsPageError("when must be SettingIs(...) or FeatureOn(...)")
        if self.guards and (self.manage is not None or self.shown == "system"):
            raise SettingsPageError(
                f"{self.area}/{self.key} guards whoever saves its page; it names no "
                "manage permission of its own and is not system"
            )
        if self.checks is not None and not all(
            act and all(isinstance(code, str) and code for code in act)
            for act in self.checks
        ):
            raise SettingsPageError(
                f"{self.area}/{self.key}: each act it checks names its rights"
            )
        if self.shown == "system" and self.manage is not None:
            raise SettingsPageError(
                f"{self.area}/{self.key} is system (read-only); it has no manage "
                "permission to name"
            )

    @property
    def ref(self) -> tuple[str, str]:
        return (self.area, self.key)


@dataclass(frozen=True, slots=True)
class SettingsGroup:
    """A named section of the settings area. The app lists them; a tenant renames
    and orders them."""

    code: str
    title: LocalizedText
    order: int = 0

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise SettingsPageError(f"group code is not stable: {self.code!r}")


@dataclass(frozen=True, slots=True)
class SettingsOverviewRow:
    """One value of a page the module draws itself, as the settings area counts,
    searches and lists it. ``source`` is ``company`` or ``default``; a secret has
    ``secret=True`` and its value is never shown."""

    label: str
    value: str
    source: str
    secret: bool = False

    def __post_init__(self) -> None:
        if self.source not in ("company", "default"):
            raise SettingsPageError(f"overview source is not known: {self.source!r}")


@dataclass(frozen=True, slots=True)
class SettingsPageSpec:
    code: str
    title: str | LocalizedText
    group: str
    order: int = 0
    fields: Sequence[SettingsField] = field(default_factory=tuple)
    #: A route name on this module's staff web surface, for a page the module
    #: draws itself (Branding, Users). ``None``: the settings area draws the
    #: fields.
    route: str | None = None
    #: Extra words that find this page. Values and secrets are never searched.
    search: Sequence[str] = field(default_factory=tuple)
    read: str | None = None
    manage: str | None = None
    #: The page's sections, in order. A page with fields declares them and every
    #: field names one; a page with a ``route`` draws itself and needs none.
    sections: Sequence[SettingsSection] = field(default_factory=tuple)
    #: For a page with a ``route``: ``(db, tenant_id, words) -> rows``, so its
    #: values are counted, searched and listed with every other setting.
    overview: (
        Callable[[Any, Any, Mapping[str, str]], Sequence[SettingsOverviewRow]] | None
    ) = None
    #: ``(db, tenant_id) -> (words, values)`` or ``None``: what is so now and
    #: should be known before something here is changed, said above the fields.
    standing: (
        Callable[[Any, Any], tuple[LocalizedText, Mapping[str, Any]] | None] | None
    ) = None

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise SettingsPageError(f"settings page code is not stable: {self.code!r}")
        if not _CODE.fullmatch(self.group):
            raise SettingsPageError(f"group code is not stable: {self.group!r}")
        title = self.title
        if isinstance(title, str):
            title = LocalizedText(f"settings.page.{self.code}.title", title)
        object.__setattr__(self, "title", title)
        fields = tuple(self.fields)
        object.__setattr__(self, "fields", fields)
        object.__setattr__(self, "search", tuple(self.search))
        object.__setattr__(self, "sections", tuple(self.sections))
        if not fields and self.route is None:
            raise SettingsPageError(
                f"page {self.code!r} has no fields and no route: it would be empty"
            )
        refs = [f.ref for f in fields]
        if len(set(refs)) != len(refs):
            raise SettingsPageError(f"page {self.code!r} lists a field twice")


def field_token(area: str, key: str) -> str:
    """The posted name of a field, derived from its key: a reordered or changed
    page can never make an open form write another setting."""
    return hashlib.sha256(f"{area}/{key}".encode()).hexdigest()[:12]


class SettingsPageRegistry:
    """Every declared page, with the module that declared it."""

    __slots__ = ("_exempt", "_pages")

    def __init__(
        self,
        pages: Iterable[tuple[str, SettingsPageSpec]] = (),
        exempt: Iterable[SettingsExempt] = (),
    ) -> None:
        self._exempt: dict[tuple[str, str], str] = {e.ref: e.reason for e in exempt}
        self._pages: dict[str, tuple[str, SettingsPageSpec]] = {}
        for owner, page in pages:
            if page.code in self._pages:
                raise SettingsPageError(
                    f"settings page {page.code!r} declared by both "
                    f"{self._pages[page.code][0]!r} and {owner!r}"
                )
            self._pages[page.code] = (owner, page)
            seen: dict[str, tuple[str, str]] = {}
            for f in page.fields:
                token = field_token(f.area, f.key)
                if seen.setdefault(token, f.ref) != f.ref:
                    raise SettingsPageError(
                        f"settings page {page.code!r}: {seen[token]} and {f.ref} "
                        f"give the same posted name {token!r}"
                    )

    @classmethod
    def from_manifests(cls, manifests: Iterable[AnyManifest]) -> SettingsPageRegistry:
        manifests = tuple(manifests)
        return cls(
            [
                (m.name, page)
                for m in manifests
                for page in getattr(m, "settings_pages", ())
            ],
            [e for m in manifests for e in getattr(m, "settings_exempt", ())],
        )

    def exempt_reason(self, area: str, key: str) -> str | None:
        """The declared reason a setting has no page, if it has one."""
        return self._exempt.get((area, key))

    def pages(self) -> tuple[SettingsPageSpec, ...]:
        return tuple(p for _, p in self._pages.values())

    def owner(self, code: str) -> str:
        return self._pages[code][0]

    def page_of(self, area: str, key: str) -> SettingsPageSpec | None:
        for _, page in self._pages.values():
            if any(f.ref == (area, key) for f in page.fields):
                return page
        return None

    def __bool__(self) -> bool:
        return bool(self._pages)


def merge_settings_groups(
    manifests: Iterable[AnyManifest],
    app_groups: Iterable[SettingsGroup] = (),
) -> tuple[SettingsGroup, ...]:
    """The groups in force: the app's own (which win, so it may relabel, reorder
    or merge), then each code a module declares that the app did not.

    Two modules declaring one code must agree on its default title, as with
    words; the first declaration's order is kept."""
    merged: dict[str, SettingsGroup] = {}
    app = tuple(app_groups)
    for group in app:
        if group.code in merged:
            raise SettingsPageError(f"the app declares group {group.code!r} twice")
        merged[group.code] = group
    from_modules: dict[str, tuple[str, SettingsGroup]] = {}
    for manifest in manifests:
        for group in getattr(manifest, "settings_groups", ()):
            held = from_modules.get(group.code)
            if held is not None and held[1].title.default != group.title.default:
                raise SettingsPageError(
                    f"group {group.code!r} is declared by {held[0]!r} and "
                    f"{manifest.name!r} with different titles "
                    f"({held[1].title.default!r}, {group.title.default!r})"
                )
            if held is None:
                from_modules[group.code] = (manifest.name, group)
    for code, (_, group) in from_modules.items():
        merged.setdefault(code, group)
    return tuple(sorted(merged.values(), key=lambda g: (g.order, g.code)))


def validate_settings_pages(
    manifests: Iterable[AnyManifest],
    *,
    groups: Collection[str] | None,
    permissions: PermissionCatalogue,
    flags: FlagCatalogue,
    secret_settings: Collection[tuple[str, str]] = (),
    registered_settings: Collection[tuple[str, str]] | None = None,
    owned_settings: Collection[tuple[str, str]] = (),
    owned_settings_incomplete: Collection[str] = (),
    wording: WordingRegistry | None = None,
) -> SettingsPageRegistry:
    """Fail the start on any incoherent page. Returns the registry on success.

    ``groups`` are the app's group codes; ``None`` is only legal when no page is
    declared. ``registered_settings`` (area, key) pairs are checked for existence
    when given; ``secret_settings`` marks the ones a condition may not name.
    """
    manifests = tuple(manifests)
    registry = SettingsPageRegistry.from_manifests(manifests)
    _check_exempt(manifests, registered_settings, registry)
    if owned_settings_incomplete:
        raise SettingsPageError(
            "settings declare an owner without a place to change them (or a place "
            "without an owner): " + ", ".join(sorted(owned_settings_incomplete))
        )
    if registered_settings is not None:
        # Every composed MODULE is checked, whether or not it declares anything: one that
        # owns an area and places none of its settings does not start. (A legacy
        # feature manifest has no settings contract and is not a module.) A spec registered at
        # import by a module this assembly does not compose is not its to place.
        areas = {
            str(a)
            for m in manifests
            if hasattr(
                m, "settings_pages"
            )  # modules carry the contract; legacy features do not
            for a in getattr(m, "setting_domains", ())
        }
        loose = undeclared_settings(
            manifests,
            [ref for ref in registered_settings if ref[0] in areas],
            owned_settings,
        )
        if loose:
            raise SettingsPageError(
                "settings with no page, no reason for having none and no owning "
                "command: " + ", ".join(f"{a}/{k}" for a, k in loose)
            )
    if not registry:
        return registry
    declared_groups = {g.code for g in merge_settings_groups(manifests)}
    if groups is None and not declared_groups:
        raise SettingsPageError(
            "settings pages are declared but neither the assembly nor a module "
            "lists any settings groups"
        )
    groups = sorted(set(groups or ()) | declared_groups)
    owners = {m.name: m for m in manifests}
    seen: dict[tuple[str, str], str] = {}
    kernel_areas = {str(d) for d in KERNEL_SETTING_DOMAINS}
    secrets = set(secret_settings)
    conditional = {
        f.ref for page in registry.pages() for f in page.fields if f.when is not None
    }

    for page in registry.pages():
        owner = registry.owner(page.code)
        manifest = owners[owner]
        if page.group not in groups:
            raise SettingsPageError(
                f"page {page.code!r} names unknown group {page.group!r}; the app "
                f"lists {sorted(groups)}"
            )
        own_areas = set(getattr(manifest, "setting_domains", ()))
        _check_sections(page)
        for what, perm in (("read", page.read), ("manage", page.manage)):
            if perm is None:
                raise SettingsPageError(
                    f"page {page.code!r} names no {what} permission: every page "
                    "says who may see it and who may change it"
                )
            if not permissions.is_declared(perm):
                raise SettingsPageError(
                    f"page {page.code!r} names undeclared permission {perm!r}"
                )
        if page.route is not None:
            routes = {
                p.route_name
                for surface in getattr(manifest, "web_surfaces", ())
                for p in surface.pages
            }
            if page.route not in routes:
                raise SettingsPageError(
                    f"page {page.code!r} route {page.route!r} is not a page of "
                    f"module {owner!r}'s web surface"
                )
        for f in page.fields:
            if f.area == str(PERSONAL_DOMAIN):
                raise SettingsPageError(
                    f"page {page.code!r} field {f.area}/{f.key}: personal choices "
                    "belong to one person and are never a tenant settings field"
                )
            if f.area == WORDING_AREA:
                _check_wording_field(page, f, owner, wording)
            elif (
                f.area not in own_areas
                and f.area not in kernel_areas
                and not _of_own_contribution(manifest, manifests, f.area, f.key)
            ):
                raise SettingsPageError(
                    f"page {page.code!r} field {f.area}/{f.key}: area {f.area!r} "
                    f"does not belong to module {owner!r}"
                )
            if f.ref in seen:
                raise SettingsPageError(
                    f"field {f.area}/{f.key} is on both {seen[f.ref]!r} and "
                    f"{page.code!r}"
                )
            seen[f.ref] = page.code
            if registered_settings is not None and f.ref not in registered_settings:
                raise SettingsPageError(
                    f"page {page.code!r} field {f.area}/{f.key} is not a registered "
                    "setting"
                )
            for perm in (f.read, f.manage):
                if perm is not None and not permissions.is_declared(perm):
                    raise SettingsPageError(
                        f"field {f.area}/{f.key} names undeclared permission {perm!r}"
                    )
            _check_condition(
                page, f, own_areas, conditional, secrets, flags, registered_settings
            )
    return registry


def _of_own_contribution(
    manifest: AnyManifest,
    manifests: Sequence[AnyManifest],
    area: str,
    key: str,
) -> bool:
    """Whether the setting exists because of something this module contributed.

    A module that owns an area may derive settings from each entry added to one
    of its extension points, keyed ``<entry key>.<name>``. The entry is the
    contributor's, so the contributor's page places them.
    """
    points = {
        point.name: point.key
        for owner in manifests
        if area in getattr(owner, "setting_domains", ())
        for point in getattr(owner, "extension_points", ())
    }
    return any(
        given.point in points
        and key.startswith(f"{getattr(given.entry, points[given.point])}.")
        for given in getattr(manifest, "contributions", ())
    )


def _check_exempt(
    manifests: Sequence[AnyManifest],
    registered: Collection[tuple[str, str]] | None,
    registry: SettingsPageRegistry,
) -> None:
    kernel_areas = {str(d) for d in KERNEL_SETTING_DOMAINS}
    for manifest in manifests:
        own = set(getattr(manifest, "setting_domains", ())) | kernel_areas
        for e in getattr(manifest, "settings_exempt", ()):
            if e.area not in own:
                raise SettingsPageError(
                    f"{e.area}/{e.key} is exempt in {manifest.name!r}, which does "
                    "not own that area"
                )
            if registered is not None and e.ref not in registered:
                raise SettingsPageError(
                    f"exempt setting {e.area}/{e.key} is not a registered setting"
                )
            if registry.page_of(e.area, e.key) is not None:
                raise SettingsPageError(
                    f"{e.area}/{e.key} is on a page and also exempt"
                )


def _check_sections(page: SettingsPageSpec) -> None:
    """Every field of a page sits in a declared section; none holds too many."""
    if not page.fields:
        return
    codes = [sec.code for sec in page.sections]
    if not codes or len(set(codes)) != len(codes):
        raise SettingsPageError(
            f"page {page.code!r} needs unique declared sections for its fields"
        )
    counts: dict[str, int] = {}
    for f in page.fields:
        if f.section not in codes:
            raise SettingsPageError(
                f"page {page.code!r} field {f.area}/{f.key} is in no declared "
                f"section ({f.section!r})"
            )
        counts[f.section] = counts.get(f.section, 0) + 1
    for code, n in counts.items():
        if n > SECTION_MAX:
            raise SettingsPageError(
                f"page {page.code!r} section {code!r} has {n} settings, over "
                f"{SECTION_MAX}; divide it by meaning"
            )


def _check_wording_field(
    page: SettingsPageSpec,
    f: SettingsField,
    owner: str,
    wording: WordingRegistry | None,
) -> None:
    """A page may carry only its OWN module's words, values and columns."""
    where = f"page {page.code!r} field {f.area}/{f.key}"
    if wording is None:
        raise SettingsPageError(f"{where}: no wording registry to check ownership")
    stem, _, kind = f.key.rpartition(".")
    try:
        if kind == "words":
            found = stem if stem in wording.modules() else None
        elif kind == "values":
            found = wording.list_owner(stem)
        elif kind == "columns":
            found = wording.catalogue_owner(stem)
        else:
            found = None
    except KeyError:
        found = None
    if found != owner:
        raise SettingsPageError(
            f"{where}: wording belongs to module {found!r}, not {owner!r}"
        )


def _check_condition(
    page: SettingsPageSpec,
    f: SettingsField,
    own_areas: set[str],
    conditional: set[tuple[str, str]],
    secrets: set[tuple[str, str]],
    flags: FlagCatalogue,
    registered: Collection[tuple[str, str]] | None,
) -> None:
    when = f.when
    where = f"page {page.code!r} field {f.area}/{f.key}"
    if when is None:
        return
    if isinstance(when, FeatureOn):
        if not flags.is_declared(when.flag):
            raise SettingsPageError(
                f"{where}: condition names undeclared flag {when.flag!r}"
            )
        return
    target = (when.area, when.key)
    if when.area not in own_areas:
        raise SettingsPageError(
            f"{where}: a condition may only name the module's own setting, not "
            f"{when.area}/{when.key} (another module's)"
        )
    if target in secrets:
        raise SettingsPageError(f"{where}: a condition may not name a secret")
    if target == f.ref:
        raise SettingsPageError(f"{where}: a field cannot depend on itself")
    if target in conditional:
        raise SettingsPageError(
            f"{where}: a condition may not name another conditional field "
            f"{when.area}/{when.key}"
        )
    if registered is not None and target not in registered:
        raise SettingsPageError(
            f"{where}: condition names unknown setting {when.area}/{when.key}"
        )


__all__ = [
    "field_token",
    "undeclared_settings",
    "SHOWN",
    "WIDGETS",
    "Condition",
    "FeatureOn",
    "SettingIs",
    "SettingsField",
    "EXEMPT_REASONS",
    "SettingsExempt",
    "SettingsGroup",
    "SettingsPageError",
    "SettingsPageRegistry",
    "SettingsOverviewRow",
    "SettingsPageSpec",
    "SettingsSection",
    "SECTION_MAX",
    "merge_settings_groups",
    "validate_settings_pages",
]
