"""A composed app has exactly one owner per route and per declared surface.

Staff sign-in is a facet's login, submit and logout routes, so two modules that
could each sign staff in cannot both be composed. Stated over manifests only: no
module is named. Checked for the reference assembly and for every installable
module together. Composition runs in a subprocess so module tables never reach
this session's metadata.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_REPORT = """
import json
from dotmac_kernel.features import FeatureManifest
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import surface_router_routes
from tests.reference_app.composition import full_assembly
from app.assembly import assembly

def report(spec):
    prefixes = {f.code: f.url_prefix.rstrip("/") for f in spec.web_facets}
    routes, surfaces = [], []
    for raw in spec.modules:
        m = raw if isinstance(raw, ModuleManifest) else ModuleManifest.from_feature(raw)
        groups = [("", "api", m.api_routers), ("", "legacy", m.web_routers)]
        for s in m.web_surfaces:
            surfaces.append([m.code, s.code])
            if s.facet in prefixes:
                groups.append((prefixes[s.facet], s.code, s.routers))
        for prefix, code, routers in groups:
            for router in routers:
                for r in surface_router_routes(router, owner=m.code, code=code):
                    for method in getattr(r, "methods", None) or ():
                        routes.append([method, prefix + r.path, m.code, code, r.name])
    signin = [
        [f.code, ref.module, ref.surface, ref.route_name]
        for f in spec.web_facets
        for ref in (*f.entry_routes, f.login_route, f.logout_route)
        if ref is not None
    ]
    return {"routes": routes, "surfaces": surfaces, "signin": signin}

print(json.dumps({"reference": report(assembly), "all": report(full_assembly())}))
"""


def _clashes(routes: list[list[str]]) -> dict[str, list[str]]:
    owners: dict[str, set[str]] = {}
    for method, path, module, surface, _name in routes:
        owners.setdefault(f"{method} {path}", set()).add(f"{module}/{surface}")
    return {key: sorted(found) for key, found in owners.items() if len(found) > 1}


def _reports() -> dict:
    done = subprocess.run(  # noqa: S603 - this interpreter, own source
        [sys.executable, "-c", _REPORT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_one_owner_per_route_and_surface_and_sign_in_resolves() -> None:
    for name, report in _reports().items():
        assert report["routes"], name
        assert _clashes(report["routes"]) == {}, name
        surfaces = [tuple(s) for s in report["surfaces"]]
        assert len(surfaces) == len(set(surfaces)), name
        assert report["signin"], name
        for facet, module, surface, route in report["signin"]:
            owned = {
                (r[2], r[3])
                for r in report["routes"]
                if (r[2], r[3], r[4]) == (module, surface, route)
            }
            # The kernel's own built-in surfaces are not module manifests.
            if module != "kernel_platform":
                assert owned == {(module, surface)}, (name, facet, module, route)


def test_the_check_sees_two_owners_of_one_route() -> None:
    routes = [
        ["GET", "/admin/login", "one", "signin", "login_page"],
        ["GET", "/admin/login", "two", "legacy", "login_page"],
    ]
    assert _clashes(routes) == {"GET /admin/login": ["one/signin", "two/legacy"]}
