"""The question asked just before a notice is sent: is it too old, and is what
it tells still so? The answer is recorded on the message's row."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel import access_holds
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.delivery_dispatch import register_send_check
from dotmac_kernel.display import company_day
from dotmac_kernel.portal_auth import access_of_party
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notices import OWN_MONEY, installed_notices

logger = logging.getLogger(__name__)

STALE: Final[str] = "stale"
WITHDRAWN: Final[str] = "withdrawn"
#: Held back when it was to leave: the reader is suspended by now.
SUSPENDED: Final[str] = "suspended"
_AGAIN_IN = 900


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _held_by_suspension(db: Session, tenant_id: UUID, row: NoticeMessage) -> bool:
    """The rule the message was raised under, asked again: it may have waited
    while its reader was suspended."""
    party_id = row.party_id
    if party_id is None or party_id not in access_holds.suspended(db, tenant_id):
        return False
    notice = installed_notices().get(row.notice_code)
    if notice is None:
        return not row.for_customer
    if notice.way_in or notice.privately:
        return False
    outside = set(notice.outside or ())
    if not row.for_customer or not outside:
        return True
    if outside >= set(notice.audiences):
        return False
    # it also goes to staff, and the row doesn't say as which this one was named
    return not any(
        access_of_party(db, tenant_id=tenant_id, audience=name, party_id=party_id)
        for name in outside
    )


def _private_word(db: Session, tenant_id: UUID, row: NoticeMessage) -> None:
    """The date-only mail in place of the one held. Where it can't be made,
    nothing is decided and the send is asked again later."""
    from dotmac_template_studio.notice_service import raise_notice  # it asks us

    try:
        with db.begin_nested():
            raise_notice(
                db,
                tenant_id,
                OWN_MONEY,
                key=row.dedupe_key,
                values={
                    "day": f"{company_day(db, tenant_id, datetime.now(UTC)):%-d %B}"
                },
                audiences={"payee": [row.party_id]},
            )
    except Exception as error:
        logger.warning("private word failed error=%s", type(error).__name__)
        raise DeliveryDeferred(
            "the private word could not be made", retry_after=_AGAIN_IN
        ) from None


def check_notice(db: Session, tenant_id: UUID, dispatch_id: UUID) -> str | None:
    row = db.scalar(
        select(NoticeMessage).where(
            NoticeMessage.tenant_id == tenant_id,
            NoticeMessage.dispatch_id == dispatch_id,
        )
    )
    if row is None:
        return None  # not a notice
    if row.status in (WITHDRAWN, SUSPENDED):
        return row.status  # taken back or held back: no road sends it again
    if row.not_after is not None and datetime.now(UTC) > _aware(row.not_after):
        row.status, row.reason = STALE, "too_old"
        db.flush()
        return STALE
    if _held_by_suspension(db, tenant_id, row):
        notice = installed_notices().get(row.notice_code)
        if notice is not None and notice.own_money:
            _private_word(db, tenant_id, row)
        row.status = SUSPENDED
        db.flush()
        return SUSPENDED
    if not row.needs_check:
        return None
    notice = installed_notices().get(row.notice_code)
    if notice is None or notice.still_valid is None:
        raise DeliveryDeferred("the notice's check is not here", retry_after=_AGAIN_IN)
    try:
        reason = notice.still_valid(db, tenant_id, row.dedupe_key)
    except Exception as error:  # nothing is sent on a check that did not answer
        logger.warning(
            "notice check failed notice=%s error=%s",
            row.notice_code,
            type(error).__name__,
        )
        raise DeliveryDeferred(
            "the notice's check failed", retry_after=_AGAIN_IN
        ) from None
    if not reason:
        return None
    row.status, row.reason = WITHDRAWN, str(reason)[:100]
    db.flush()
    return WITHDRAWN


register_send_check(check_notice)

__all__ = ["STALE", "SUSPENDED", "WITHDRAWN", "check_notice"]
