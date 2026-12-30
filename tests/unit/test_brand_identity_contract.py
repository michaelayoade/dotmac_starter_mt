"""B1: the brand identity contract.

No source set: output identical to today. Source set: `brand.json`, `BRAND_*`
and `ui_branding` have no effect. The kernel imports no module.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel import branding
from dotmac_kernel.brand_identity import (
    BrandIdentity,
    BrandIdentityError,
    BrandScope,
    LegalIdentity,
    identity_as_brand,
    ignored_legacy_sources,
    log_ignored_legacy_sources,
    validate_brand_source,
)

KERNEL = Path(branding.__file__).parent


class _Source:
    def __init__(self, tenant_name: str = "Tenant Co") -> None:
        self.tenant_name = tenant_name
        self.calls: list[tuple] = []

    def defaults(self) -> BrandIdentity:
        return BrandIdentity(display_name="Product Default", product_name="Prod")

    def resolve(self, db, tenant_id, scopes=(), as_of=None) -> BrandIdentity:
        self.calls.append((tenant_id, tuple(scopes), as_of))
        return BrandIdentity(
            display_name=self.tenant_name,
            primary_color="#112233",
            logo="file-1",
            version=7,
            sources={"display_name": "tenant", "primary_color": "tenant"},
        )

    def legal_identity(self, db, tenant_id, *, scope, as_of=None):
        return None


class _App:
    def __init__(self, source=None) -> None:
        self.state = SimpleNamespace(brand_source=source)


class _Request:
    def __init__(self, source=None, tenant=None) -> None:
        self.scope = {"app": _App(source)}
        self.state = SimpleNamespace(tenant=tenant)


def _tenant():
    return SimpleNamespace(id="00000000-0000-0000-0000-000000000001")


def test_no_source_set_the_static_brand_is_unchanged() -> None:
    branding.reset_brand_cache()
    request = _Request(source=None)
    assert branding.brand_source_of(request) is None
    assert branding.default_brand_for(request) == branding.get_brand()
    assert branding.get_request_identity(request, db=None) is None
    got = branding.get_request_branding(request, db=None)
    assert got == branding.get_brand()
    assert request.state.branding is got


def test_source_set_answers_and_the_legacy_inputs_have_no_effect(
    monkeypatch, tmp_path
) -> None:
    (tmp_path / "brand.json").write_text('{"BRAND_NAME": "From File"}')
    monkeypatch.setenv("BRAND_CONFIG_PATH", str(tmp_path / "brand.json"))
    monkeypatch.setenv("BRAND_NAME", "From Env")
    branding.reset_brand_cache()

    def boom(*_a, **_k):
        raise AssertionError("ui_branding must not be read when a source is set")

    monkeypatch.setattr(branding, "load_branding", boom)
    source = _Source()
    request = _Request(source=source, tenant=_tenant())
    got = branding.get_request_branding(request, db=object())
    assert got["name"] == "Tenant Co"
    assert got["primary_color"] == "#112233"
    assert got["logo_url"] == "/branding/logo?v=7"
    assert got["theme_url"] == "/branding/theme.css?v=7"
    assert "From Env" not in str(got) and "From File" not in str(got)
    branding.reset_brand_cache()


def test_no_tenant_uses_the_product_default_without_the_database() -> None:
    request = _Request(source=_Source())
    got = branding.get_request_branding(request, db=None)
    assert got["name"] == "Product Default"
    assert got["product_name"] == "Prod"
    # nothing supplied: the kernel's neutral colour, not an empty value
    assert got["primary_color"] == branding._DEFAULTS["primary_color"]
    assert branding.default_brand_for(request)["name"] == "Product Default"


def test_the_identity_is_read_once_per_request_and_scopes_are_passed() -> None:
    source = _Source()
    request = _Request(source=source, tenant=_tenant())
    first = branding.get_request_identity(request, db=object())
    again = branding.get_request_identity(request, db=object())
    assert first is again and len(source.calls) == 1
    scopes = (BrandScope("reseller", "r-1"), BrandScope("tenant"))
    branding.get_request_identity(request, db=object(), scopes=scopes)
    assert source.calls[-1][1] == scopes


def test_legacy_names_are_logged_never_their_values(monkeypatch, caplog) -> None:
    monkeypatch.setenv("BRAND_NAME", "s3cret-brand-value")
    with caplog.at_level(logging.WARNING, logger="dotmac_kernel.brand_identity"):
        present = log_ignored_legacy_sources()
    assert "BRAND_NAME" in present
    assert "BRAND_NAME" in caplog.text
    assert "s3cret-brand-value" not in caplog.text
    monkeypatch.delenv("BRAND_NAME")
    assert "BRAND_NAME" not in ignored_legacy_sources()


def test_the_installations_own_address_is_not_called_ignored(
    monkeypatch, caplog
) -> None:
    monkeypatch.setenv("BRAND_APP_URL", "https://books.example.test")
    branding.reset_brand_cache()
    try:
        with caplog.at_level(logging.WARNING, logger="dotmac_kernel.brand_identity"):
            assert "BRAND_APP_URL" not in log_ignored_legacy_sources()
        assert "BRAND_APP_URL" not in caplog.text
        # and it is read, whatever the source says (health page, own host name)
        assert branding.get_brand()["app_url"] == "https://books.example.test"
    finally:
        branding.reset_brand_cache()


def test_a_source_that_does_not_answer_the_contract_stops_the_start() -> None:
    with pytest.raises(BrandIdentityError):
        validate_brand_source(object())

    class Bad(_Source):
        def defaults(self):
            return {"name": "x"}

    with pytest.raises(BrandIdentityError):
        validate_brand_source(Bad())
    assert validate_brand_source(_Source())


def test_a_legal_identity_is_always_whole() -> None:
    with pytest.raises(BrandIdentityError):
        LegalIdentity(legal_name="Reseller Ltd", legal_address=(" ",), level="reseller")
    assert LegalIdentity("Dotmac Ltd", ("1 Road",), "tenant").level == "tenant"


def test_identity_validation() -> None:
    with pytest.raises(BrandIdentityError):
        BrandIdentity(primary_color="red")
    with pytest.raises(BrandIdentityError):
        BrandIdentity(sources={"nonsense": "tenant"})
    with pytest.raises(BrandIdentityError):
        BrandIdentity(version=-1)
    assert BrandIdentity(sources={"tagline": "tenant"}).source_of("tagline") == "tenant"


def test_a_new_version_is_a_new_link() -> None:
    old = identity_as_brand(BrandIdentity(logo="a", version=1), {"name": "N"})
    new = identity_as_brand(BrandIdentity(logo="a", version=2), {"name": "N"})
    assert old["logo_url"] != new["logo_url"]
    assert identity_as_brand(BrandIdentity(version=2), {"name": "N"})["logo_url"] == ""


NEW_MODULES = ("brand_identity", "settings_pages", "wording")


@pytest.mark.parametrize("name", NEW_MODULES)
def test_the_kernel_imports_no_module(name: str) -> None:
    tree = ast.parse((KERNEL / f"{name}.py").read_text())
    imported = {
        (n.module or "").split(".")[0]
        if isinstance(n, ast.ImportFrom)
        else a.name.split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in (n.names if isinstance(n, ast.Import) else [n])
    }
    foreign = {m for m in imported if m.startswith("dotmac") and m != "dotmac_kernel"}
    assert not foreign, foreign
    assert not any(
        "brand_profiles" in ast.unparse(n)
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
    )


def test_two_resellers_are_different_scopes() -> None:
    a, b = BrandScope("reseller", "r-1"), BrandScope("reseller", "r-2")
    assert a != b and a.level == b.level
    with pytest.raises(BrandIdentityError):
        BrandScope("reseller", " ")
    assert LegalIdentity(
        "A Ltd", ("1 Road", "Lagos"), "reseller", scope_id="r-1"
    ).legal_address == ("1 Road", "Lagos")


def test_a_nameless_product_default_stops_the_start() -> None:
    class Nameless(_Source):
        def defaults(self):
            return BrandIdentity(product_name="Prod")

    with pytest.raises(BrandIdentityError, match="display name"):
        validate_brand_source(Nameless())
