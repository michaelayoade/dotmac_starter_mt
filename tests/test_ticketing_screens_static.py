"""Ticket screens: declarations and templates, no database needed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dotmac_ticketing import ports
from dotmac_ticketing.manifest import module as core
from dotmac_ticketing.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_ticketing.screens import ports as screen_ports
from dotmac_ticketing.screens import router
from dotmac_ticketing.screens.manifest import module
from dotmac_ui.entities import EntityTable


def test_manifest_declares_the_new_truth() -> None:
    # One module, `ticketing`. The screens add presentation and nothing else:
    # the tables, rights, audit actions and events are the core's.
    assert module.code == "ticketing"
    assert {"records", "files", "customers"} == set(module.dependencies)
    assert module.tables == core.tables
    assert module.permissions == core.permissions
    # the definition adds one name per status action, and nothing else
    assert set(module.audit_actions) - set(core.audit_actions) == {
        f"ticketing.ticket.{code}"
        for code in (
            "resolve",
            "reopen",
            "pend",
            "await_customer",
            "hold",
            "close",
            "cancel",
        )
    }
    assert tuple(core.tables) == TENANT_TABLES
    assert tuple(core.platform_tables) == PLATFORM_TABLES
    perms = {p.code: set(p.default_roles) for p in core.permissions}
    assert perms == {
        "ticketing.read": {"agent", "supervisor", "admin"},
        "ticketing.work": {"agent", "supervisor", "admin"},
        "ticketing.administer": {"supervisor", "admin"},
        "ticketing.export": {"supervisor", "admin"},
        "ticketing.regulator": {"admin"},
    }
    assert set(core.audit_actions) == {
        "ticketing.ticket.create", "ticketing.ticket.update",
        "ticketing.ticket.transition", "ticketing.ticket.assign",
        "ticketing.ticket.merge", "ticketing.confirmation.ask",
        "ticketing.confirmation.settle",
        "ticketing.comment.add", "ticketing.comment.edit",
        "ticketing.comment.delete", "ticketing.comment.attach",
        "ticketing.comment.mentions",
    }  # fmt: skip
    assert set(core.outbox_event_types) == {
        "ticketing.ticket.created", "ticketing.ticket.changed",
        "ticketing.ticket.status_changed", "ticketing.ticket.assigned",
        "ticketing.ticket.merged", "ticketing.ticket.confirmation_asked",
        "ticketing.ticket.confirmation_settled",
        "ticketing.comment.added", "ticketing.ticket.mentioned",
    }  # fmt: skip
    (surface,) = module.web_surfaces
    assert surface.facet == "staff_admin"
    # Each page's name is declared once, on the surface (the route-title gate
    # refuses an undeclared page); the record is named in the page heading, and
    # the navigation label is derived from the declared page.
    assert {page.route_name for page in surface.pages} == {
        "ticketing_ticket_list",
        "ticketing_ticket_page",
    }
    assert surface.navigation[0].label is None
    assert {p.route_name: p.title.default for p in surface.pages}[
        "ticketing_ticket_list"
    ] == "Tickets"


def test_adapters_issue_no_queries_of_their_own() -> None:
    source = Path(router.__file__).read_text(encoding="utf-8")
    for banned in ("select(", "db.execute", "db.query", "db.commit", "rollback("):
        assert banned not in source, banned


def test_ports_refuse_missing_or_wrong_pieces() -> None:
    ports.clear_ticketing_ports()
    screen_ports.clear_screen_ports()
    with pytest.raises(ports.TicketingPortsNotInstalled):
        ports.ticketing_ports()
    with pytest.raises(screen_ports.ScreenPortsNotInstalled):
        screen_ports.screen_ports()

    class NotSubjects:
        pass

    with pytest.raises(TypeError):
        screen_ports.ScreenPorts(EntityTable([]), NotSubjects(), lambda db: None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        ports.install_ticketing_ports("nope")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        screen_ports.install_screen_ports("nope")  # type: ignore[arg-type]
    spec = screen_ports.ticket_kind_spec()
    assert (
        spec.kind == "ticket" and spec.peekable and spec.permission == "ticketing.read"
    )


def test_the_staff_shell_names_every_control_and_declares_an_icon() -> None:
    from html.parser import HTMLParser
    from pathlib import Path

    import dotmac_staff_workspace
    import dotmac_ui
    from dotmac_ui.navigation import NavEntry, Workspace, build_menu
    from jinja2 import Environment, FileSystemLoader

    menu = build_menu(
        (Workspace("a", "A", "overview", 1),),
        {"x": "a"},
        (NavEntry("x", "X", "/x", 1),),
        "/x",
    )
    env = Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())), autoescape=True
    )
    html = str(
        env.get_template("dotmac_ui/components/shell_parts.html").module.shell_frame(
            menu, "/search", sign_out_url="/out", csrf_token="t", user_name="Pat"
        )
    )

    class Names(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.open: list[list] = []
            self.unnamed: list[dict] = []

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if (
                tag in ("button", "summary", "select", "textarea")
                or (tag == "input" and a.get("type") != "hidden")
                or (tag == "a" and "href" in a)
            ):
                self.open.append([tag, a, ""])

        def handle_data(self, data):
            for item in self.open:
                item[2] += data.strip()

        def handle_endtag(self, tag):
            for i in range(len(self.open) - 1, -1, -1):
                if self.open[i][0] == tag:
                    _, a, text = self.open.pop(i)
                    if not (text or a.get("aria-label") or a.get("title")):
                        self.unnamed.append(a)
                    break

    parser = Names()
    parser.feed(re.sub(r"<template.*?</template>", "", html, flags=re.S))
    assert parser.unnamed == []
    shell = Path(dotmac_staff_workspace.__file__).parent / "templates" / "shell.html"
    assert 'rel="icon"' in shell.read_text()


def test_a_new_reason_on_the_same_status_reads_as_a_real_text_in_the_history() -> None:
    from types import SimpleNamespace

    from dotmac_ticketing.screens.records import _group_text

    line = SimpleNamespace(
        field="status_reason",
        old_value=None,
        new_value="waiting_on_customer",
        origin="transition",
    )
    text = _group_text([line], {})
    assert text == "Reason: none \u2192 Waiting on customer"
    changed = SimpleNamespace(
        field="status_reason",
        old_value="waiting_on_customer",
        new_value="waiting_on_parts",
        origin="transition",
    )
    assert "Waiting on parts" in _group_text([changed], {}) and text


def test_who_is_shown_with_the_kind_and_unknown_stays_unknown() -> None:
    from dotmac_ticketing.screens.records import who_text

    assert who_text("Ada", "staff", None) == "Ada (Staff)"
    assert who_text("Bo", "employee", "bo@example.test") == "Bo (Employee)"
    assert who_text(None, "customer", "c@example.test") == "c@example.test (Customer)"
    assert who_text(None, "rule", None) == "Rule"
    assert who_text(None, None, None) == "Unknown"  # never "staff" by default
    assert who_text("Ada", None, None) == "Ada"
