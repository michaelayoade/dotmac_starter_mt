"""What sign-in and access administration show the outside world is pinned.

Routes, permissions, settings, audit actions, the event type, wording rows,
menu entries, template namespaces and the session cookie are the values the
reference app had when they lived in three packages. Composed in a fresh
process, because the settings registry is process-global.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PINNED = Path(__file__).with_name("staff_workspace_identity.json")

_DUMP = r"""
import json, re
from dotmac_kernel.audit_actions import active_audit_actions
from dotmac_kernel.outbox_event_types import active_outbox_event_types
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.settings_resolver import all_specs
from dotmac_kernel.testing.route_inventory import route_inventory
from app.main import app

path = re.compile(r"^/(auth|access-admin|admin/(login|logout|access))(/|$)")
codes = ("access_admin", "staff_auth", "staff_workspace")
ours = lambda value: value.split(".")[0] in codes
permissions = active_permissions()
words = app.state.wording_registry
web = app.state.web_surface_registry
print("PINNED" + json.dumps({
    "routes": sorted(
        [m, p, re.sub(r"^web:([a-z_]+):[a-z_]+:[a-z_]+:", r"web:\1:", n)]
        for m, p, n in route_inventory(app) if path.match(p)),
    "permissions": sorted(
        [c, sorted(permissions.spec(c).default_roles), permissions.spec(c).description]
        for c in permissions.codes() if ours(c)),
    "audit_actions": sorted(
        a for a in active_audit_actions()._owner_by_action if ours(a)),
    "outbox_event_types": sorted(
        a for a in active_outbox_event_types()._owner_by_event_type if ours(a)),
    "settings": sorted(
        [str(s.domain), s.key, repr(s.default), sorted(map(str, s.allowed or ()))]
        for s in all_specs() if ours(s.key) or str(s.domain) == "auth"),
    "words": {m: sorted(words.word_ids(m)) for m in codes},
    "navigation": sorted(
        [s.contribution.facet, n.code, n.label.message_id, n.order]
        for s in web.surfaces for n in s.navigation if ours(n.code)),
    "namespaces": sorted(
        [kind, package.namespace]
        for s in web.surfaces
        for kind, package in (
            ("template", s.contribution.templates),
            ("static", s.contribution.static_assets))
        if package is not None
        and package.namespace.split("_")[0] in ("access", "staff")),
    "cookies": sorted(
        [code, p.session.cookie_name, p.session.cookie_path]
        for code, p in web._profiles.items() if code == "tenant_staff_session"),
}))
"""


def test_sign_in_and_access_look_exactly_as_before() -> None:
    # A probe, not a deployment: an unstated environment is production.
    env = os.environ | {"PYTHONPATH": str(ROOT), "ENVIRONMENT": "test"}
    done = subprocess.run(  # noqa: S603 -- this interpreter, fixed script
        [sys.executable, "-c", _DUMP],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    line = next(x for x in done.stdout.splitlines() if x.startswith("PINNED"))
    assert json.loads(line.removeprefix("PINNED")) == json.loads(PINNED.read_text())
