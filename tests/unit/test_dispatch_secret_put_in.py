"""A message with a secret part can be loaded to be sent, with the part in it.

The text got the secret and the old name of the text kept the old one, which the
message refuses: no invitation and no password link could go out.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import delivery_dispatch as dispatch
from dotmac_kernel.delivery_providers import OutboundMessage

TEXT = f"Open this: {dispatch.SECRET_PART}"


@pytest.mark.parametrize(
    ("secret", "sent"),
    [("made-up", "Open this: made-up"), ("", TEXT)],
    ids=["with", "without"],
)
def test_the_secret_is_put_in_when_it_is_loaded(monkeypatch, secret, sent) -> None:
    one, tenant = uuid4(), uuid4()
    content = {
        "channel": "email",
        "address": "ada@example.com",
        "category": "transactional",
        "subject": "Made up",
    }
    kept = OutboundMessage(dispatch_id=one, body=None, text=TEXT, html=None, **content)
    row = SimpleNamespace(
        dispatch_id=one,
        tenant_id=tenant,
        status="pending",
        redacted_at=None,
        html_body=None,
        headers=None,
        attachments=None,
        content_fingerprint=kept.request_fingerprint,
        **content,
    )
    found = SimpleNamespace(scalar_one_or_none=lambda: row)
    monkeypatch.setattr(dispatch, "_unsealed", lambda _row: (TEXT, secret))
    loaded = dispatch.load_dispatch(
        SimpleNamespace(execute=lambda _statement: found), tenant, one
    )
    assert loaded.message.text == loaded.message.body == sent
