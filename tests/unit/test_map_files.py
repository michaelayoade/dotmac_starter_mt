"""Map files served by the app: what is served, to whom, and how."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import map_files
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.map_files import find_map_file, mount_map_files
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import BrowserSecurityPlane
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "maps"
    root.mkdir()
    (root / "area.pmtiles").write_bytes(b"0123456789")
    (tmp_path / "outside.pmtiles").write_bytes(b"secret")
    (root / "link.pmtiles").symlink_to(tmp_path / "outside.pmtiles")
    (root / "notes.txt").write_text("x")
    (root / "folder.pmtiles").mkdir()
    return root


@pytest.mark.parametrize(
    "name",
    [
        "../outside.pmtiles",
        "..%2Foutside.pmtiles",
        "link.pmtiles",
        "notes.txt",
        "folder.pmtiles",
        "missing.pmtiles",
        ".area.pmtiles",
        "",
    ],
)
def test_only_map_files_directly_in_the_folder_are_found(folder, name) -> None:
    assert find_map_file(str(folder), name) is None


def test_no_folder_and_a_relative_folder_find_nothing(folder) -> None:
    assert find_map_file("", "area.pmtiles") is None
    assert find_map_file("maps", "area.pmtiles") is None
    assert find_map_file(str(folder), "area.pmtiles") == (
        folder.resolve() / "area.pmtiles"
    )


class _Registry:
    def __init__(self) -> None:
        planes = {"staff": BrowserSecurityPlane.TENANT, "platform": None}
        self.surfaces = [
            SimpleNamespace(contribution=SimpleNamespace(facet=code))
            for code in ("staff", "platform", "open")
        ]
        self._facets = {
            code: SimpleNamespace(
                code=code,
                url_prefix=prefix,
                authentication_profile=None if code == "open" else code,
            )
            for code, prefix in (
                ("staff", "/admin"),
                ("platform", "/platform"),
                ("open", "/"),
            )
        }
        self._planes = planes

    def facet(self, code):
        return self._facets[code]

    def authentication_profile(self, code):
        plane = self._planes[code] or BrowserSecurityPlane.PLATFORM
        return SimpleNamespace(security_plane=plane)


def _refuse() -> None:
    raise HTTPException(status_code=401)


@pytest.fixture
def client(folder, monkeypatch):
    monkeypatch.setattr(map_files, "stored_map_directory", lambda db: str(folder))
    app = FastAPI()
    mount_map_files(app, _Registry())
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[require_tenant] = lambda: None
    app.dependency_overrides[require_web_party] = _refuse
    return TestClient(app)


def test_each_tenant_facet_keeps_its_own_sign_in(client) -> None:
    paths = {route.path: route.name for route in client.app.routes}
    assert paths["/admin/maps/{name}"] == "web:staff:kernel:maps:map_file"
    assert "/platform/maps/{name}" not in paths
    assert client.get("/admin/maps/area.pmtiles").status_code == 401
    public = client.get("/maps/area.pmtiles")
    assert public.status_code == 200
    assert public.headers["cache-control"].startswith("public")


def test_ranges_revalidation_and_missing_files(client) -> None:
    client.app.dependency_overrides[require_web_party] = lambda: None
    url = "/admin/maps/area.pmtiles"
    whole = client.get(url)
    assert whole.content == b"0123456789"
    assert whole.headers["cache-control"] == "private, max-age=3600"
    part = client.get(url, headers={"Range": "bytes=2-4"})
    assert (part.status_code, part.content) == (206, b"234")
    assert part.headers["content-range"] == "bytes 2-4/10"
    again = client.get(url, headers={"If-None-Match": whole.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")
    assert client.head(url).headers["content-length"] == "10"
    assert client.get(url, headers={"Range": "bytes=50-60"}).status_code == 416
    for name in ("link.pmtiles", "missing.pmtiles", "notes.txt"):
        assert client.get(f"/admin/maps/{name}").status_code == 404
