"""Every declared page of the assembled app opens (real PostgreSQL)."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from urllib.parse import quote

from dotmac_kernel import platform_auth
from dotmac_kernel.config import settings
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.models_platform import PlatformSession
from dotmac_kernel.platform_web import PLATFORM_COOKIE
from dotmac_kernel.security import hash_token
from dotmac_kernel.web_surfaces import qualified_route_name, surface_router_routes
from dotmac_records import bin as recycle
from dotmac_ticketing.bin import TICKET_RECORD_TYPE
from fastapi.testclient import TestClient

from app.main import app
from tests.test_admin_portal_e2e import web_login
from tests.test_ticketing_screens_pg import _staff, subjects  # noqa: F401
from tests.test_ticketing_screens_support import seed_ticket


def _browser(host: str) -> TestClient:
    """One failing page must not hide the others."""
    client = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    client.headers["Host"] = host
    return client


def _declared() -> dict[tuple[str, str], str]:
    """(facet, "owner.surface:route") -> path, for every declared page."""
    found = {}
    for surface in app.state.web_surface_registry.surfaces:
        owner, one = surface.owner, surface.contribution
        for router in one.routers:
            for route in surface_router_routes(router, owner=owner, code=one.code):
                name = qualified_route_name(one.facet, owner, one.code, route.name)
                if name in surface.pages and "GET" in route.methods:
                    found[(one.facet, f"{owner}.{one.code}:{route.name}")] = route.path
    return found


def _first(page: str, pattern: str) -> str:
    found = re.search(pattern, page)
    assert found, f"no {pattern} on the page"
    return html.unescape(found[1])


def test_every_declared_page_of_the_assembled_app_opens(
    admin_session,
    tenant_a,
    platform_admin,
    subjects,  # noqa: F811
) -> None:
    email = "pages-admin@a.example.com"
    me = _staff(admin_session, tenant_a, email, "admin")
    staff = _browser(f"{tenant_a.slug}.localhost")
    web_login(staff, email)

    token, expires_at = platform_auth.issue_platform_token(platform_admin.id)
    admin_session.add(
        PlatformSession(
            admin_id=platform_admin.id,
            token_hash=hash_token(token),
            expires_at=expires_at,
        )
    )
    admin_session.commit()
    operator = _browser(settings.platform_root_domain)
    operator.cookies.set(PLATFORM_COOKIE, token)

    kept = seed_ticket(admin_session, tenant_a, me, "Kept").id
    binned = seed_ticket(admin_session, tenant_a, me, "Binned").id
    # the bin's own road, which the ticket's "Delete" action takes
    recycle.delete_record(
        admin_session,
        tenant_id=tenant_a.id,
        code=TICKET_RECORD_TYPE,
        record_id=binned,
        actor_id=me,
        now=datetime.now(UTC),
    )
    admin_session.commit()

    pages = _declared()
    assert pages, "no declared page was found"

    def opens(address: str, client=staff) -> str:
        response = client.get(address)
        assert response.status_code == 200, (address, response.status_code)
        return response.text

    records_settings = opens("/admin/settings/page/reference.records")
    history = opens("/admin/history")
    notices = opens("/admin/notices")
    bin_page = opens("/admin/bin")
    # The value of each path parameter; a new parameterised page has to add its own.
    values = {
        "settings_admin.staff:page": {"code": "reference.records"},
        "settings_admin.staff:field_history": {
            "code": "reference.records",
            "index": _first(
                records_settings, r"/reference\.records/history/([^\"?/]+)"
            ),
        },
        "audit_history.history:history_entry": dict(
            zip(
                ("source", "entry_id"),
                _first(history, r'href="[^"]*/admin/history/([^"?]+/[^"?]+)').split(
                    "/"
                ),
                strict=True,
            )
        ),
        "records.staff:remove_form": {
            "entry_id": _first(bin_page, r"/admin/bin/([0-9a-f-]{36})/")
        },
        "ticketing.staff:ticketing_ticket_page": {"record_id": str(kept)},
        "staff_workspace.staff:peek": {
            "kind": "ticket",
            "record_id": str(kept),
        },
    }
    # A notice's page exists only where a module declares a notice.
    notice = re.search(r'href="[^"]*/admin/notices/(?!preferences)([^"?/]+)', notices)
    # The settings index leads to the first page; the old edit path leads to the
    # record's edit action.
    answers = {"staff_workspace.staff:peek": 303, "settings_admin.staff:index": 303}
    if notice:
        values["template_studio.staff:notice"] = {"code": notice[1]}
    else:
        assert not active_contributions("template_studio.notices")
        answers["template_studio.staff:notice"] = 404
    facets = {
        "staff_admin": ("/admin", staff),
        "platform_admin": ("/platform", operator),
    }

    failed = []
    for (facet, key), path in sorted(pages.items()):
        prefix, client = facets[facet]
        given = values.get(key, {})
        address = prefix + re.sub(
            r"\{(\w+)(?::\w+)?\}",
            lambda m, given=given: quote(given.get(m[1], f"missing-{m[1]}")),
            path,
        )
        if key.endswith(":login_page"):
            client = _browser(f"{tenant_a.slug}.localhost")
        response = client.get(address)
        expected = answers.get(key, 200)
        if response.status_code != expected:
            failed.append((key, address, response.status_code))
    assert not failed, "\n".join(map(str, failed))
    assert not (set(values) | set(answers)) - {key for _, key in pages}
