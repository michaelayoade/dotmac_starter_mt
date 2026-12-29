"""B1: the settings-page contract and its start-up checks."""

from __future__ import annotations

import dataclasses

import pytest
from dotmac_kernel.contributions import Contribution, ExtensionPoint
from dotmac_kernel.flags import FeatureFlagSpec, FlagCatalogue
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionCatalogue, PermissionSpec
from dotmac_kernel.settings_pages import (
    FeatureOn,
    SettingIs,
    SettingsPageError,
    SettingsPageRegistry,
    SettingsSection,
    validate_settings_pages,
)
from dotmac_kernel.settings_pages import (
    SettingsField as _Field,
)
from dotmac_kernel.settings_pages import (
    SettingsPageSpec as _Page,
)
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebPage,
    WebSurfaceContribution,
)
from fastapi import APIRouter


def SettingsField(*args, **kwargs):
    """Every field sits in the one section these pages declare unless a test says."""
    kwargs.setdefault("section", "main")
    return _Field(*args, **kwargs)


def SettingsPageSpec(*args, **kwargs):
    if kwargs.get("fields"):
        kwargs.setdefault(
            "sections", (SettingsSection("main", LocalizedText("t.main", "Main")),)
        )
    return _Page(*args, **kwargs)


@pytest.fixture(autouse=True)
def _restore_the_spec_registry():
    """These tests register specs for made-up modules; never leak them."""
    from dotmac_kernel import settings_resolver

    saved = dict(settings_resolver._REGISTRY)
    yield
    settings_resolver._REGISTRY.clear()
    settings_resolver._REGISTRY.update(saved)


GROUPS = ["support", "system"]
R = "ticketing.settings"


def _manifest(code="ticketing", pages=(), **extra) -> ModuleManifest:
    base = {
        "setting_domains": (code,),
        "permissions": (PermissionSpec(f"{code}.settings"),),
        "feature_flags": (FeatureFlagSpec(f"{code}.beta"),),
    }
    base.update(extra)
    return ModuleManifest(code=code, version="1", settings_pages=tuple(pages), **base)


def _check(manifests, groups=GROUPS, **kw):
    manifests = tuple(manifests)
    return validate_settings_pages(
        manifests,
        groups=groups,
        permissions=PermissionCatalogue.from_manifests(manifests),
        flags=FlagCatalogue.from_manifests(manifests),
        **kw,
    )


def _page(*fields, code="ticketing.support", **kw) -> SettingsPageSpec:
    kw.setdefault("read", "ticketing.settings")
    kw.setdefault("manage", "ticketing.settings")
    return SettingsPageSpec(
        code=code, title="Support", group="support", fields=fields, **kw
    )


def test_a_coherent_page_passes_and_is_found_by_field() -> None:
    page = _page(
        SettingsField("ticketing", "auto_close", widget="switch", shown="common"),
        SettingsField(
            "ticketing",
            "auto_close_days",
            widget="number",
            when=SettingIs("ticketing", "auto_close", True),
        ),
        SettingsField("display", "timezone", widget="searchable_choice"),
    )
    registry = _check([_manifest(pages=[page])])
    assert registry.page_of("ticketing", "auto_close") is page
    assert registry.page_of("ticketing", "nothing") is None
    assert page.title.message_id == "settings.page.ticketing.support.title"


def test_an_unknown_group_stops_the_start() -> None:
    page = SettingsPageSpec(
        code="p", title="P", group="mystery", fields=(SettingsField("ticketing", "a"),)
    )
    with pytest.raises(SettingsPageError, match="unknown group"):
        _check([_manifest(pages=[page])])


def test_pages_without_any_group_list_stop_the_start() -> None:
    with pytest.raises(SettingsPageError, match="lists any settings groups"):
        _check([_manifest(pages=[_page(SettingsField("ticketing", "a"))])], groups=None)
    assert not _check([_manifest()], groups=None)  # no pages: legal


def test_an_undeclared_permission_stops_the_start() -> None:
    page = _page(SettingsField("ticketing", "a"), manage="ghost.manage")
    with pytest.raises(SettingsPageError, match="undeclared permission"):
        _check([_manifest(pages=[page])])
    field_level = _page(SettingsField("ticketing", "a", read="ghost.read"))
    with pytest.raises(SettingsPageError, match="undeclared permission"):
        _check([_manifest(pages=[field_level])])
    ok = _page(SettingsField("ticketing", "a"), manage="ticketing.settings")
    assert _check([_manifest(pages=[ok])])


def test_a_missing_route_stops_the_start() -> None:
    page = SettingsPageSpec(
        code="p", title="P", group="support", route="ghost_page", read=R, manage=R
    )
    with pytest.raises(SettingsPageError, match="route"):
        _check([_manifest(pages=[page])])
    surface = WebSurfaceContribution(
        code="console",
        facet="staff_admin",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
        pages=(WebPage("real_page", LocalizedText("p.title", "P")),),
    )
    good = SettingsPageSpec(
        code="p", title="P", group="support", route="real_page", read=R, manage=R
    )
    assert _check([_manifest(pages=[good], web_surfaces=(surface,))])


def test_a_doubled_field_stops_the_start() -> None:
    a = _page(SettingsField("ticketing", "x"), code="a")
    b = _page(SettingsField("ticketing", "x"), code="b")
    with pytest.raises(SettingsPageError, match="is on both"):
        _check([_manifest(pages=[a, b])])
    with pytest.raises(SettingsPageError, match="lists a field twice"):
        _page(SettingsField("ticketing", "x"), SettingsField("ticketing", "x"))
    with pytest.raises(SettingsPageError, match="declared by both"):
        SettingsPageRegistry(
            [
                ("m", _page(SettingsField("ticketing", "x"))),
                ("n", _page(SettingsField("ticketing", "y"))),
            ]
        )


def test_a_field_of_another_modules_area_is_refused() -> None:
    page = _page(SettingsField("billing", "currency"))
    with pytest.raises(SettingsPageError, match="does not belong"):
        _check([_manifest(pages=[page])])


def test_a_condition_on_a_secret_is_refused() -> None:
    page = _page(
        SettingsField("ticketing", "token", widget="secret"),
        SettingsField("ticketing", "x", when=SettingIs("ticketing", "token", "abc")),
    )
    with pytest.raises(SettingsPageError, match="secret"):
        _check([_manifest(pages=[page])], secret_settings={("ticketing", "token")})


def test_a_condition_on_another_module_is_refused() -> None:
    page = _page(
        SettingsField("ticketing", "x", when=SettingIs("billing", "enabled", True))
    )
    other = _manifest(code="billing")
    with pytest.raises(SettingsPageError, match="own setting"):
        _check([_manifest(pages=[page]), other])


def test_a_condition_on_another_conditional_field_is_refused() -> None:
    first = _page(
        SettingsField("ticketing", "a"),
        SettingsField("ticketing", "b", when=SettingIs("ticketing", "a", True)),
        code="first",
    )
    # the target (b) is itself conditional; c depends on it from another page
    second = _page(
        SettingsField("ticketing", "c", when=SettingIs("ticketing", "b", True)),
        code="second",
    )
    with pytest.raises(SettingsPageError, match="another conditional field"):
        _check([_manifest(pages=[first, second])])


def test_a_condition_on_an_unknown_setting_or_flag_is_refused() -> None:
    unknown = _page(
        SettingsField("ticketing", "x", when=SettingIs("ticketing", "nope", 1))
    )
    with pytest.raises(SettingsPageError, match="unknown setting"):
        _check([_manifest(pages=[unknown])], registered_settings={("ticketing", "x")})
    flag = _page(SettingsField("ticketing", "x", when=FeatureOn("ghost.flag")))
    with pytest.raises(SettingsPageError, match="undeclared flag"):
        _check([_manifest(pages=[flag])])
    ok = _page(SettingsField("ticketing", "x", when=FeatureOn("ticketing.beta")))
    assert _check([_manifest(pages=[ok])])


def test_field_declaration_refusals() -> None:
    with pytest.raises(SettingsPageError, match="widget"):
        SettingsField("a", "b", widget="json_editor")
    with pytest.raises(SettingsPageError, match="shown"):
        SettingsField("a", "b", shown="hidden")
    with pytest.raises(SettingsPageError, match="read-only"):
        SettingsField("a", "b", shown="system", manage="x.manage")
    with pytest.raises(SettingsPageError, match="empty"):
        SettingsPageSpec(code="p", title="P", group="support")


def test_a_field_cannot_depend_on_itself() -> None:
    page = _page(SettingsField("ticketing", "a", when=SettingIs("ticketing", "a", 1)))
    with pytest.raises(SettingsPageError, match="itself"):
        _check([_manifest(pages=[page])])


# -- the start-up wiring through create_app ----------------------------------


def _spec(modules=(), **extra):
    from dotmac_kernel import ProductAssemblySpec
    from dotmac_kernel.api_documentation import api_documentation_policy

    return ProductAssemblySpec(
        api_documentation=api_documentation_policy("development"),
        name="pages-test",
        modules=tuple(modules),
        **extra,
    )


def test_create_app_refuses_a_bad_settings_page_at_start() -> None:
    from dotmac_kernel import create_app

    page = SettingsPageSpec(
        code="p", title="P", group="mystery", fields=(SettingsField("ticketing", "a"),)
    )
    with pytest.raises(SettingsPageError, match="unknown group"):
        create_app(_spec([_manifest(pages=[page])], settings_groups=[]))


def test_create_app_keeps_the_registries_and_the_source_on_app_state() -> None:
    from dotmac_kernel import create_app
    from dotmac_kernel.brand_identity import BrandIdentity
    from dotmac_kernel.settings_pages import SettingsGroup

    class Source:
        def defaults(self):
            return BrandIdentity(display_name="Default Co")

        def resolve(self, db, tenant_id, scopes=(), as_of=None):
            return self.defaults()

        def legal_identity(self, db, tenant_id, *, level, as_of=None):
            return None

    from dotmac_kernel.setting_value_types import SettingValueType
    from dotmac_kernel.settings_models import SettingDomain
    from dotmac_kernel.settings_resolver import SettingSpec, register_specs

    register_specs(
        [
            SettingSpec(
                domain=SettingDomain("ticketing"),
                key="a",
                value_type=SettingValueType("string"),
                default="",
                description="A test setting.",
            )
        ]
    )
    page = _page(SettingsField("ticketing", "a"))
    group = SettingsGroup("support", LocalizedText("settings.group.support", "Support"))
    app = create_app(
        _spec([_manifest(pages=[page])], settings_groups=[group], branding=Source())
    )
    assert app.state.settings_page_registry.page_of("ticketing", "a") is page
    assert app.state.brand_source.defaults().display_name == "Default Co"
    assert app.state.wording_registry is not None


def test_create_app_without_a_source_leaves_the_legacy_path() -> None:
    from dotmac_kernel import create_app

    assert create_app(_spec()).state.brand_source is None


def test_a_bad_brand_source_stops_the_start() -> None:
    from dotmac_kernel import create_app
    from dotmac_kernel.brand_identity import BrandIdentityError

    with pytest.raises(BrandIdentityError):
        create_app(_spec(branding=object()))


def test_a_page_without_read_and_manage_stops_the_start() -> None:
    for kw in ({"read": None}, {"manage": None}):
        with pytest.raises(SettingsPageError, match="names no"):
            _check([_manifest(pages=[_page(SettingsField("ticketing", "a"), **kw)])])


def test_the_personal_area_is_never_a_settings_field() -> None:
    page = _page(SettingsField("personal", "ticket.list.columns"))
    with pytest.raises(SettingsPageError, match="personal"):
        _check([_manifest(pages=[page])])


def test_a_page_may_carry_only_its_own_modules_wording() -> None:
    from dotmac_kernel.web_surfaces import LocalizedText
    from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec, WordingRegistry

    def cat(code):
        return ColumnCatalogueSpec(
            code=code, columns=(ColumnSpec("n", LocalizedText(f"{code}.n", "N")),)
        )

    mine = _manifest(pages=[], column_catalogues=(cat("ticket.list"),))
    other = ModuleManifest(
        code="billing", version="1", column_catalogues=(cat("invoice.list"),)
    )
    wording = WordingRegistry.from_manifests([mine, other])

    def check(key):
        page = _page(SettingsField("wording", key))
        manifest = _manifest(pages=[page], column_catalogues=(cat("ticket.list"),))
        manifests = (manifest, other)
        return validate_settings_pages(
            manifests,
            groups=GROUPS,
            permissions=PermissionCatalogue.from_manifests(manifests),
            flags=FlagCatalogue.from_manifests(manifests),
            wording=wording,
        )

    assert check("ticket.list.columns")
    with pytest.raises(SettingsPageError, match="belongs to module"):
        check("invoice.list.columns")
    with pytest.raises(SettingsPageError, match="belongs to module"):
        check("nothing.columns")


def test_a_module_declares_its_own_groups() -> None:
    from dotmac_kernel.settings_pages import SettingsGroup, merge_settings_groups
    from dotmac_kernel.web_surfaces import LocalizedText

    own = SettingsGroup("support2", LocalizedText("g.support2", "Support"), 5)
    page = SettingsPageSpec(
        code="p",
        title="P",
        group="support2",
        fields=(SettingsField("ticketing", "a"),),
        read=R,
        manage=R,
    )
    m = _manifest(pages=[page], settings_groups=(own,))
    assert _check([m], groups=None)  # the app lists none: the module's are enough
    assert _check([m], groups=["system"])
    # an undeclared code still stops the start
    stray = SettingsPageSpec(
        code="q",
        title="Q",
        group="nowhere",
        fields=(SettingsField("ticketing", "b"),),
        read=R,
        manage=R,
    )
    with pytest.raises(SettingsPageError, match="unknown group"):
        _check([_manifest(pages=[stray], settings_groups=(own,))])
    # the app may relabel or reorder: its own declaration wins
    relabelled = SettingsGroup("support2", LocalizedText("app.g", "Help desk"), 1)
    (g,) = merge_settings_groups([m], [relabelled])
    assert g.title.default == "Help desk" and g.order == 1


def test_two_modules_agree_on_a_group_or_the_start_stops() -> None:
    from dotmac_kernel.settings_pages import SettingsGroup, merge_settings_groups
    from dotmac_kernel.web_surfaces import LocalizedText

    def mod(code, title):
        return _manifest(
            code=code,
            settings_groups=(SettingsGroup("sys", LocalizedText("g.sys", title)),),
        )

    assert len(merge_settings_groups([mod("a", "System"), mod("b", "System")])) == 1
    with pytest.raises(SettingsPageError, match="different titles"):
        merge_settings_groups([mod("a", "System"), mod("b", "Platform")])


def test_a_field_in_no_declared_section_stops_the_start():
    page = _Page(
        code="p",
        title="P",
        group="support",
        fields=(_Field("ticketing", "a"),),
        sections=(SettingsSection("main", LocalizedText("t.main", "Main")),),
        read="ticketing.settings",
        manage="ticketing.settings",
    )
    with pytest.raises(SettingsPageError, match="no declared section"):
        _check([_manifest(pages=[page])])


def test_a_section_over_the_maximum_stops_the_start():
    fields = tuple(_Field("ticketing", f"k{i}", section="main") for i in range(21))
    page = _Page(
        code="p",
        title="P",
        group="support",
        fields=fields,
        sections=(SettingsSection("main", LocalizedText("t.main", "Main")),),
        read="ticketing.settings",
        manage="ticketing.settings",
    )
    with pytest.raises(SettingsPageError, match="divide it"):
        _check([_manifest(pages=[page])])


def test_two_keys_that_give_the_same_posted_name_stop_the_start(monkeypatch):
    """The posted name is a hash of the key; a collision would let one field write
    another, so a page that has one is refused when the registry is built."""
    from dotmac_kernel import settings_pages as sp

    monkeypatch.setattr(sp, "field_token", lambda area, key: "same")
    page = _page(
        SettingsField("display", "timezone"),
        SettingsField("lists", "bulk_cap"),
        code="clash.page",
    )
    with pytest.raises(SettingsPageError, match="same posted name"):
        sp.SettingsPageRegistry([("owner", page)])


def test_an_owner_without_a_place_or_a_place_without_an_owner_stops_the_start() -> None:
    with pytest.raises(SettingsPageError, match="owner without a place"):
        _check(
            [_manifest()],
            registered_settings=(),
            owned_settings_incomplete=("display/timezone",),
        )


def test_every_composed_module_is_checked_even_if_it_declares_nothing() -> None:
    """A module that owns a setting area and places none of it does not start,
    whether or not it declares any page or reason."""
    quiet = _manifest("quiet")
    assert not quiet.settings_pages
    with pytest.raises(SettingsPageError, match="quiet/level"):
        _check([quiet], registered_settings=(("quiet", "level"),))


@dataclasses.dataclass(frozen=True)
class _Use:
    code: str


def _files_and_contributor(*keys: str) -> tuple[ModuleManifest, ModuleManifest]:
    """An owner that derives settings from contributed uses, and a contributor
    whose page places some of them."""
    files = _manifest("files", extension_points=(ExtensionPoint("files.uses", _Use),))
    page = _page(*(SettingsField("files", key) for key in keys))
    contributor = _manifest(
        pages=[page],
        contributions=(Contribution("files.uses", _Use("ticketing.upload")),),
    )
    return files, contributor


def test_a_page_places_the_settings_of_its_own_contribution() -> None:
    registry = _check(_files_and_contributor("ticketing.upload.max_bytes"))
    assert registry.page_of("files", "ticketing.upload.max_bytes") is not None


@pytest.mark.parametrize(
    "key", ["other.upload.max_bytes", "ticketing.uploads", "max_bytes"]
)
def test_a_page_places_no_other_setting_of_that_area(key) -> None:
    with pytest.raises(SettingsPageError, match="does not belong"):
        _check(_files_and_contributor(key))
