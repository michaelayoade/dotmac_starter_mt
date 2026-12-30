"""Typed variables and the settings-based brand."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_template_studio import RenderContext
from dotmac_template_studio.brand import settings_brand
from dotmac_template_studio.rendering import RenderRefusedError
from dotmac_template_studio.typed import ValueFormats, format_values


def _context(**kwargs) -> RenderContext:
    return RenderContext(
        name="claim",
        variables=("count", "total", "due", "at", "note"),
        lists={"lines": ("amount",)},
        **kwargs,
    )


TYPES = {
    "count": "integer",
    "total": "decimal",
    "due": "date",
    "at": "datetime",
    "amount": "decimal",
}


def test_typed_values_are_written_with_the_formats() -> None:
    context = _context(types=TYPES)
    values = {
        "count": 1200,
        "total": Decimal("1234.50"),
        "due": date(2026, 12, 22),
        "at": datetime(2026, 12, 22, 9, 0, tzinfo=UTC),
        "note": "n",
        "lines": [{"amount": Decimal("9000")}],
    }

    written = format_values(
        values,
        context.types,
        context.lists,
        ValueFormats(date_format="%d/%m/%Y", timezone="Africa/Lagos"),
    )

    assert written == {
        "count": "1,200",
        "total": "1,234.50",
        "due": "22/12/2026",
        "at": "2026-12-22 10:00",
        "note": "n",
        "lines": [{"amount": "9,000"}],
    }
    plain = ValueFormats(group_thousands=False)
    assert format_values(values, context.types, context.lists, plain)["total"] == (
        "1234.50"
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("count", "12"),
        ("count", True),
        ("total", 1.5),
        ("total", Decimal("NaN")),
        ("due", datetime(2026, 1, 1, tzinfo=UTC)),
        ("at", datetime(2026, 1, 1)),
    ],
)
def test_a_value_of_another_type_is_refused(name, value) -> None:
    with pytest.raises(RenderRefusedError):
        format_values({name: value}, TYPES, {}, ValueFormats())


@pytest.mark.parametrize("types", [{"absent": "date"}, {"total": "money"}])
def test_a_context_refuses_a_bad_type_declaration(types) -> None:
    with pytest.raises(ValueError, match="render context"):
        _context(types=types)


def test_the_settings_brand_gives_only_what_a_recipient_can_use(monkeypatch) -> None:
    from dotmac_kernel import branding

    monkeypatch.setattr(
        branding,
        "load_branding",
        lambda db, tenant: {
            "name": "Acme",
            "tagline": "",
            "logo_url": "/static/logo.png",
            "primary_color": "#112233",
            "other": "x",
        },
    )

    spec = settings_brand()

    assert spec.resolver(None, uuid4()) == {
        "brand_name": "Acme",
        "brand_primary_color": "#112233",
    }
    assert "brand_name" not in spec.optional


def test_a_published_render_writes_typed_values(db, tenant_row) -> None:
    from dotmac_template_studio import register_contexts, service
    from dotmac_template_studio.contexts import get_context

    context = RenderContext(
        name="typed_publish",
        variables=("total", "due"),
        types={"total": "decimal", "due": "date"},
    )
    register_contexts(context)
    assert get_context("typed_publish").types["total"] == "decimal"
    template = service.create_template(
        db,
        tenant_row.id,
        slug="typed",
        channel="email",
        context="typed_publish",
        name="Typed",
    )
    version = service.create_version(
        db, tenant_row.id, template.id, subject="s", body="{total} due {due}"
    )
    service.publish_version(db, tenant_row.id, template.id, version.version)

    assert service.render_published(
        db,
        tenant_row.id,
        "typed",
        "email",
        {"total": Decimal("5000.00"), "due": date(2027, 1, 2)},
    ) == ("s", "5,000.00 due 02 Jan 2027")


def test_the_organisations_display_settings_are_used(monkeypatch) -> None:
    import dotmac_settings_admin.specs  # noqa: F401 - declares `display`
    from dotmac_template_studio import service

    stored = {
        "timezone": "Africa/Lagos",
        "date_format": "%d/%m/%Y",
        "datetime_format": "%H:%M",
        "group_thousands": False,
    }
    monkeypatch.setattr(
        service, "resolve_setting", lambda db, spec, tenant_id: stored[spec.key]
    )

    assert service.value_formats(None, uuid4()) == ValueFormats(
        date_format="%d/%m/%Y",
        datetime_format="%H:%M",
        timezone="Africa/Lagos",
        group_thousands=False,
    )
