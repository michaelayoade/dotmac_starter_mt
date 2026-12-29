"""Content's link with publishing: an approved post that is ready can be
published.

A post, or one of its channel texts, is offered while the post is ready and its
approval stands. The texts change only while the post is a draft, so what was
approved is what goes; a changed post is approved again. With approval switched
off, "ready" alone is the company's word.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_files import record_files_road
from sqlalchemy import select

from dotmac_content.approval import clear
from dotmac_content.lifecycle import ContentItemState
from dotmac_content.models import ContentItem, ContentVariant
from dotmac_content.screens import CHANGE

__all__ = ["module"]


def offered(db: Any, tenant_id: UUID) -> list[tuple[str, str]]:
    posts = db.scalars(
        select(ContentItem)
        .where(
            ContentItem.tenant_id == tenant_id,
            ContentItem.state == ContentItemState.READY,
        )
        .order_by(ContentItem.title)
    ).all()
    found: list[tuple[str, str]] = []
    for post in posts:
        if clear(db, post, None):
            continue
        found.append((str(post.id), post.title))
        texts = db.scalars(
            select(ContentVariant.variant_key)
            .where(
                ContentVariant.tenant_id == tenant_id,
                ContentVariant.content_item_id == post.id,
            )
            .order_by(ContentVariant.variant_key)
        )
        found += [(f"{post.id}:{key}", f"{post.title} ({key})") for key in texts]
    return found


def snapshot(db: Any, tenant_id: UUID, ref: str) -> dict[str, Any] | None:
    """The words as they stand now; publishing keeps its own copy."""
    post_id, _, channel = ref.partition(":")
    try:
        post = db.get(ContentItem, UUID(post_id))
    except ValueError:
        return None
    if (
        post is None
        or post.tenant_id != tenant_id
        or post.state != ContentItemState.READY
        or clear(db, post, None)
    ):
        return None
    title, body = post.title, post.body
    if channel:
        text = db.scalars(
            select(ContentVariant).where(
                ContentVariant.tenant_id == tenant_id,
                ContentVariant.content_item_id == post.id,
                ContentVariant.variant_key == channel,
            )
        ).first()
        if text is None:
            return None
        title = text.title_override or title
        body = text.body_override or body
    road = record_files_road()
    files = 0
    if road is not None:
        # where the files can't be counted, one is taken to be there
        files = (
            1
            if road.count is None
            else road.count(db, tenant_id, "content.post", post.id)
        )
    return {
        "files": files,
        "source_ref": str(post.id),
        "title": title,
        "body": body,
        "variant_key": channel or None,
    }


def still(db: Any, tenant_id: UUID, source_ref: str) -> bool:
    """False once a post of this module was taken back from "ready"."""
    try:
        post = db.get(ContentItem, UUID(source_ref))
    except ValueError:
        return True
    return (
        post is None
        or post.tenant_id != tenant_id
        or post.state == ContentItemState.READY
    )


module: Final = ModuleManifest(
    code="content_publishing",
    version="0.1.0",
    joins=("content", "publishing"),
    effects=("none",),
    contributions=(
        Contribution(
            "publishing.sources",
            Partner(
                "content",
                SimpleNamespace(
                    right=CHANGE, offered=offered, snapshot=snapshot, still=still
                ),
            ),
        ),
    ),
)
