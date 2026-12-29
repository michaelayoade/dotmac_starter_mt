"""The card of a list too long to add up leads to its export: the address is the
staff pages' own, with the day, and only where the person may export."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from dotmac_billing import overdue
from dotmac_kernel.web_surfaces import qualified_route_name
from dotmac_reporting.web import router as reports
from dotmac_staff_workspace import measured_parts
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

_NAME = qualified_route_name("staff_admin", "reporting", "staff", "report")
_RIGHT = "billing.invoice.export"
_DATA = overdue.DATASETS[0]


def _app(link_for: tuple[str, ...]) -> FastAPI:
    app = FastAPI()
    pages = APIRouter()

    @pages.get("/reports/report", name=_NAME)
    def report(ref: str, to: str) -> dict[str, str]:
        return {"ref": ref, "to": to}

    @app.get("/card")
    def card(request: Request) -> str:
        request.state.surface_context = SimpleNamespace(facet="staff_admin")
        viewer = SimpleNamespace(holds=lambda right: right in link_for)
        return measured_parts.export_link(
            request, viewer, _DATA.code, date(2026, 3, 31)
        )

    app.include_router(pages, prefix="/admin")
    return app


@pytest.fixture(autouse=True)
def _installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(measured_parts, "installed_datasets", lambda: (_DATA,))


def test_the_link_is_followed_to_the_report_of_that_day() -> None:
    client = TestClient(_app((_RIGHT,)))
    link = client.get("/card").json()
    assert urlsplit(link).path == "/admin/reports/report"
    assert parse_qs(urlsplit(link).query)["from"] == ["2026-03-31"]
    assert client.get(link).json() == {"ref": f"data:{_DATA.code}", "to": "2026-03-31"}


def test_no_link_without_the_right() -> None:
    assert TestClient(_app(())).get("/card").json() == ""


def test_the_data_can_be_exported_and_the_report_page_is_there() -> None:
    assert _DATA.export_permission == _RIGHT
    assert "/reports/report" in {route.path for route in reports.routes}  # type: ignore[attr-defined]
