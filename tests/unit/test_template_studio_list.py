"""The templates list: the action writes through the service and keeps its
line in the trail."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import channels
from dotmac_kernel.lists import ActionRefused
from dotmac_template_studio import channel_choice, service, template_list


def test_new_template_is_made_and_recorded(db, tenant_row, monkeypatch) -> None:
    written = []
    monkeypatch.setattr(
        template_list, "write_audit_event", lambda db, **said: written.append(said)
    )
    ctx = SimpleNamespace(
        db=db, tenant_id=tenant_row.id, actor=SimpleNamespace(id=uuid4())
    )
    values = {
        "context": "email_layout",
        "code": "brand",
        "channel": "email_layout",
        "template_name": "Brand",
    }
    made = template_list._new(ctx, "", values, None)
    assert (
        str(service.get_by_slug(db, tenant_row.id, "brand", "email_layout").id) == made
    )
    assert [line["action"] for line in written] == ["template_studio.template.create"]
    for wrong in (values, {**values, "code": "Not A Code"}):
        with pytest.raises(ActionRefused):
            template_list._new(ctx, "", wrong, None)


def test_the_new_action_asks_the_manage_right() -> None:
    assert template_list.LIST.read == "template_studio.templates.read"
    (new,) = template_list.LIST.actions
    assert (new.permission, new.on) == ("template_studio.templates.manage", "list")


def test_only_set_up_channels_are_offered(db, tenant_row, monkeypatch) -> None:
    sms = SimpleNamespace(channel=SimpleNamespace(code="sms", name="SMS"))
    monkeypatch.setattr(channels, "connections_known", lambda: True)
    monkeypatch.setattr(channels, "offered", lambda *a: [sms])
    found = channel_choice.offered(db, tenant_row.id)
    assert list(found) == ["sms", "screen", "document", "email_layout"]
    row = SimpleNamespace(is_active=True, channel="email")
    assert template_list._state(row, found)["label"] == "no connection"
    row.channel = "sms"
    assert template_list._state(row, found)["label"] == "active"
