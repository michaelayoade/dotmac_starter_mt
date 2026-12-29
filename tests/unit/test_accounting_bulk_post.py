"""Journals posted over ticked rows (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import bulk_post
from dotmac_kernel.lists import ActionRefused


@pytest.mark.parametrize(
    ("status", "cash_line", "refused"),
    [
        ("DRAFT", None, ""),
        ("APPROVED", None, ""),
        ("POSTED", None, "accounting.post_many_not_now"),
        ("DRAFT", uuid4(), "lists.action.pays_out"),
    ],
)
def test_what_may_be_posted_over_ticked_rows(status, cash_line, refused) -> None:
    tenant = uuid4()
    journal = SimpleNamespace(id=uuid4(), tenant_id=tenant, status=status)
    db = SimpleNamespace(get=lambda *a: journal, scalar=lambda *a: cash_line)
    ctx = SimpleNamespace(db=db, tenant_id=tenant)
    if not refused:
        assert bulk_post._journal(ctx, journal.id) is journal
        return
    with pytest.raises(ActionRefused) as caught:
        bulk_post._journal(ctx, journal.id)
    assert caught.value.word.message_id == refused


def test_the_button_is_on_ticked_rows_only() -> None:
    assert bulk_post.POST_MANY.spec["row"] is False
    assert bulk_post.POST_MANY.spec["bulk"] == "each"
