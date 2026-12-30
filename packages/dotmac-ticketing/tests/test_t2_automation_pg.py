# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""The automation declaration points at real events, fields and commands."""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import uuid

from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import actions, automation, manifest, relations
from dotmac_ticketing.contracts import CreateTicket, TicketEdit
from dotmac_ticketing.lifecycle import Priority, Status
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    OTHER,
    STAFF,
    TEAM,
    _no_reason_needed,
    _reasons,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from ticketing_support import tenant_session


def test_every_trigger_is_a_declared_event_and_every_action_a_real_command():
    declared = set(manifest.module.outbox_event_types)
    assert {t.event for t in automation.TRIGGERS} <= declared
    assert len({t.event for t in automation.TRIGGERS}) == len(automation.TRIGGERS)
    keys = [a.key for a in automation.ACTIONS]
    assert len(keys) == len(set(keys))
    permissions = {p.code for p in manifest.module.permissions}
    edit_fields = {f.name for f in dataclasses.fields(TicketEdit)}
    for action in automation.ACTIONS:
        module, name = action.command.split(".")
        fn = getattr(importlib.import_module(f"dotmac_ticketing.{module}"), name)
        params = inspect.signature(fn).parameters
        assert action.right is None or action.right in permissions, action.key
        for given in action.supplied:
            assert given in params, (action.key, given)
        for item in action.inputs:
            if item.target.startswith("edit."):
                assert item.target[5:] in edit_fields, (action.key, item.key)
                assert "edit" in params
            else:
                assert item.target in params, (action.key, item.key)
        required = {n for n, p in params.items() if p.default is inspect.Parameter.empty and n not in ("db",)}  # fmt: skip
        covered = set(action.supplied) | {i.target.split(".")[0] for i in action.inputs}
        assert required <= covered, (action.key, required - covered)
        for item in action.inputs:
            assert (item.value_type == "enum") == bool(item.enum_values), item


def test_every_declared_field_is_really_in_the_payload(app, tenant, kit):
    ports, recorder, _, _, _ = kit
    scope = TenantScope(tenant)
    ports = dataclasses.replace(ports, roles=("helper",))
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, scope)
        kw = dict(scope=scope, actor=STAFF, holds=holds_all, ports=ports)
        a = actions.open_ticket(db, scope=scope, actor=STAFF, holds=holds_all, ports=ports, key=uuid.uuid4().hex, command=CreateTicket(title="a")).ticket  # fmt: skip
        b = actions.open_ticket(db, scope=scope, actor=STAFF, holds=holds_all, ports=ports, key=uuid.uuid4().hex, command=CreateTicket(title="b")).ticket  # fmt: skip
        actions.edit_ticket(db, ticket_id=a.id, expected_version=1, edit=TicketEdit(priority=Priority.HIGH), **kw)  # fmt: skip
        actions.assign(db, ticket_id=a.id, expected_version=2, assignee_id=OTHER, team_id=TEAM, **kw)  # fmt: skip
        actions.move_ticket(db, ticket_id=a.id, expected_version=3, target=Status.PENDING, reason="automation", **kw)  # fmt: skip
        actions.reply(db, ticket_id=a.id, body="hi", is_internal=True, key=uuid.uuid4().hex, proof=None, **kw)  # fmt: skip
        relations.merge(db, ticket_id=a.id, expected_version=4, into_id=b.id, into_version=1, reason=None, **kw)  # fmt: skip
        seen: dict[str, set[str]] = {}
        for event in recorder.events:
            seen.setdefault(event.event_type, set()).update(event.payload)
        checked = 0
        for trigger in automation.TRIGGERS:
            if trigger.event not in seen:
                continue  # confirmation events are exercised by the confirmation tests
            checked += 1
            missing = {f.key for f in trigger.fields} - seen[trigger.event]
            assert not missing, (trigger.event, missing)
        assert checked >= 6
        db.rollback()


def test_what_sub_has_and_this_does_not_is_named():
    assert automation.NOT_YET
    text = " ".join(a + b for a, b in automation.NOT_YET)
    assert "free-text area" in text and "sla_breached" in text
