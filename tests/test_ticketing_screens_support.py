# ruff: noqa: E501
"""Shared helpers for the ticket screen tests (no tests here).

`SHIMS` stand in for the shared `dotmac_ui` macros, whose templates are still
signature-only in this branch. They draw the same arguments the real macros
take, simply, so the tests can see typed text, marks and links. They prove how
the ticket templates CALL the macros, not how the real macros draw.
"""

from __future__ import annotations

import itertools
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.models import Party
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.templating import templates
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_ticketing import clear_ticketing_ports, install_ticketing_ports
from dotmac_ticketing.contracts import CreateTicket, TicketActor
from dotmac_ticketing.screens import views
from dotmac_ticketing.screens.ports import (
    ScreenPorts,
    clear_screen_ports,
    install_screen_ports,
    ticket_kind_spec,
)
from dotmac_ui.entities import EntityKindSpec, EntityRef, EntityTable
from dotmac_ui.previews import Fact, PreviewViewer, RecordPreview
from dotmac_ui.values import StateValue, StatusView
from jinja2 import ChoiceLoader, DictLoader
from sqlalchemy import select
from sqlalchemy.orm import Session

# The ticketing ports for tests live with the ticketing package's own tests.
sys.path.append(
    str(Path(__file__).resolve().parents[1] / "packages/dotmac-ticketing/tests")
)
from ticketing_reference import reference_ports

SHIMS = {
    "dotmac_ui/components/page_frame.html": """
{% macro page_frame(title, back_href=none, back_label=none, actions=(), badges=(), count=none) -%}
<div data-page-frame>{% if back_href %}<a href="{{ back_href }}">{{ back_label or "Back" }}</a>{% endif %}
<h1>{{ title }}</h1>{% if count %}<span>{{ count }}</span>{% endif %}{% for a in actions %}<a data-action="{{ a.label }}" href="{{ a.href }}">{{ a.label }}</a>{% endfor %}
{{ caller() if caller else "" }}</div>
{%- endmacro %}""",
    "dotmac_ui/components/filter_form.html": """
{% macro filter_form(view, direction_labels=none) -%}
<form method="get" action="{{ view.action }}" data-filter-form></form>
{%- endmacro %}""",
    "dotmac_ui/components/data_table.html": """
{% macro data_table(columns, rows, query=none, base_url="", label="", empty_title="No records") -%}{%- set _extra = kwargs -%}
<table aria-label="{{ label }}"><tbody>
{%- for row in rows %}<tr>{{ caller(row) }}</tr>{% else %}<tr><td>{{ empty_title }}</td></tr>{% endfor %}
</tbody></table>
{%- endmacro %}""",
    "dotmac_ui/components/pagination.html": """
{% macro pagination(meta, query, base_url) -%}{%- set _extra = kwargs -%}
<p data-total="{{ meta.total_items }}">{{ meta.total_items }}</p>
{%- endmacro %}""",
    "dotmac_ui/components/entity_link.html": """
{% macro entity_link(link) -%}
{%- if link.href %}<a href="{{ link.href }}">{{ link.label }}</a>{% else %}<span>{{ link.label }}</span>{% endif -%}
{%- endmacro %}""",
    "dotmac_ui/components/relation_panel.html": """
{% macro relation_panel(relations) -%}{%- endmacro %}""",
    "dotmac_ui/components/quick_view.html": """
{% macro quick_view_dialog(peek_url) -%}{%- endmacro %}
{% macro quick_view_body(preview, href, links) -%}
<div data-qv-record>{{ preview.ref.label }}{% for f in preview.facts %}<span>{{ f.label }}</span>{% endfor %}</div>
{%- endmacro %}""",
    "dotmac_ui/components/form_fields.html": """
{% macro csrf_field(token) -%}<input type="hidden" name="csrf_token" value="{{ token }}">{%- endmacro %}
{% macro text_field(name, label, value="", error=none, required=false, kind="text", autocomplete=none) -%}
<label>{{ label }}<input name="{{ name }}" type="{{ kind }}" value="{{ value if value is not none else '' }}"></label>
{%- endmacro %}
{% macro textarea_field(name, label, value="", error=none, required=false, rows=4) -%}
<label>{{ label }}<textarea name="{{ name }}">{{ value if value is not none else '' }}</textarea></label>
{%- endmacro %}
{% macro select_field(name, label, options, value="", error=none, required=false, blank_label=none) -%}
<label>{{ label }}<select name="{{ name }}">{% if blank_label is not none %}<option value="">{{ blank_label }}</option>{% endif %}
{%- for v, l in options %}<option value="{{ v }}"{% if v == value %} selected{% endif %}>{{ l }}</option>{% endfor %}</select></label>
{%- endmacro %}
{% macro checkbox_field(name, label, checked=false, value="true", error=none) -%}
<label><input type="checkbox" name="{{ name }}" value="{{ value }}"{% if checked %} checked{% endif %}>{{ label }}</label>
{%- endmacro %}
{% macro form_actions(submit_label, cancel_href=none, cancel_label="Cancel") -%}
<button type="submit">{{ submit_label }}</button>{% if cancel_href %}<a href="{{ cancel_href }}">{{ cancel_label }}</a>{% endif %}
{%- endmacro %}""",
}


# Only the pagination stand-in is still needed (it prints the total as a mark);
# every other shared macro is now drawn by the real dotmac_ui templates.
KEPT_SHIMS = {k: v for k, v in SHIMS.items() if k.endswith("pagination.html")}


@contextmanager
def shimmed_macros() -> Iterator[None]:
    import app.main  # noqa: F401  (composition installs the template loader)

    original = templates.env.loader
    templates.env.loader = ChoiceLoader([DictLoader(KEPT_SHIMS), original])
    templates.env.cache.clear() if templates.env.cache else None
    try:
        yield
    finally:
        templates.env.loader = original
        templates.env.cache.clear() if templates.env.cache else None


class FakeSubjects:
    """A product's customer side, held in memory and refusing other tenants."""

    label = "Customer"
    withhold = False  # the host hides every customer name and link from a viewer

    def __init__(self) -> None:
        self.customers: dict[UUID, dict[UUID, str]] = {}
        self.links: dict[UUID, UUID] = {}
        self.tenant_of_ticket: dict[UUID, UUID] = {}

    def add(self, tenant_id: UUID, subject_id: UUID, name: str) -> None:
        self.customers.setdefault(tenant_id, {})[subject_id] = name

    def options(self, db, scope: TenantScope, text: str, viewer: PreviewViewer):
        rows = self.customers.get(scope.tenant_id, {})
        return [
            EntityRef("customer", str(i), n)
            for i, n in rows.items()
            if text.casefold() in n.casefold()
        ][:20]

    def attach(self, db, scope: TenantScope, ticket_id: UUID, subject_id: UUID) -> None:
        if subject_id not in self.customers.get(scope.tenant_id, {}):
            raise BadRequestError("customer was not found in the tenant")
        self.links[ticket_id] = subject_id
        self.tenant_of_ticket[ticket_id] = scope.tenant_id

    def for_tickets(
        self, db, scope: TenantScope, ticket_ids: Sequence[UUID], viewer: PreviewViewer
    ):
        out = {}
        if self.withhold:
            return out
        for t in ticket_ids:
            s = self.links.get(t)
            if s is not None and self.tenant_of_ticket[t] == scope.tenant_id:
                out[t] = EntityRef(
                    "customer", str(s), self.customers[scope.tenant_id][s]
                )
        return out

    def ticket_ids(self, scope: TenantScope, subject_id: UUID):
        from dotmac_ticketing.models import TenantTicket

        mine = [
            t
            for t, s in self.links.items()
            if s == subject_id and self.tenant_of_ticket[t] == scope.tenant_id
        ]
        return select(TenantTicket.id).where(TenantTicket.id.in_(mine))

    def panel(self, db, scope: TenantScope, subject_id: UUID, viewer: PreviewViewer):
        name = self.customers.get(scope.tenant_id, {}).get(subject_id)
        if name is None or self.withhold:
            return None
        ref = EntityRef("customer", str(subject_id), name)
        return RecordPreview(
            ref=ref,
            status=StatusView("Active", "positive"),
            facts=(Fact("Name", StateValue.present(name)),),
        )


_numbers = itertools.count(1)


def next_number(db: Session, scope: TenantScope, key: str) -> str:
    return f"TKT-{next(_numbers)}"


def install_fake_ports(subjects: FakeSubjects) -> None:
    table = EntityTable(
        [
            ticket_kind_spec(),
            EntityKindSpec("customer", "/admin/customers/{id}", "ticketing.read"),
        ]
    )
    install_ticketing_ports(reference_ports(next_number))
    install_screen_ports(ScreenPorts(table, subjects, conflict_savepoint))


def remove_ports() -> None:
    clear_ticketing_ports()
    clear_screen_ports()


def party_id(admin_session: Session, tenant, email: str) -> UUID:
    admin_session.rollback()
    found = admin_session.scalar(
        select(Party.id).where(
            Party.tenant_id == tenant.id, Party.email == email.lower()
        )
    )
    assert found is not None
    return found


def seed_ticket(
    admin_session: Session,
    tenant,
    by: UUID,
    title: str,
    *,
    key: str | None = None,
    subject_id: UUID | None = None,
    priority=None,
    description: str | None = None,
):
    kwargs = {"priority": priority} if priority is not None else {}
    if description is not None:
        kwargs["description"] = description
    result = views.open_with_subject(
        admin_session,
        scope=TenantScope(tenant.id),
        actor=TicketActor.staff(by),
        holds=lambda _: True,
        command=CreateTicket(title=title, **kwargs),
        key=key or f"seed-{title}",
        subject_id=subject_id,
    )
    admin_session.commit()
    return result.ticket


@contextmanager
def permission_roles(overrides: Mapping[str, Sequence[str]]) -> Iterator[None]:
    """Re-declare some permissions with other default roles, then restore."""
    previous = active_permissions()
    rows = []
    for code in previous.codes():
        spec = previous.require(code)
        if code in overrides:
            spec = PermissionSpec(code, spec.description, tuple(overrides[code]))
        rows.append((previous.owner(code) or "x", spec))
    install_permissions(PermissionCatalogue(rows))
    try:
        yield
    finally:
        install_permissions(previous)
