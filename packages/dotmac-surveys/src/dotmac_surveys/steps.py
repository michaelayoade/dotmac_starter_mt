"""The status of an invitation moves by its declared action, though nobody
pressed one: a link's answer, its end, its subject's end."""

from __future__ import annotations

from contextlib import AbstractContextManager

from dotmac_kernel.audit_record import acting
from sqlalchemy.orm import Session

from dotmac_surveys.models import SurveyInvitation


def step(db: Session, code: str, cause: str) -> AbstractContextManager[None]:
    # imported here: the manifest stands on the services
    from dotmac_surveys.manifest import module

    return acting(db, module, SurveyInvitation, code, cause=cause)


__all__ = ["step"]
