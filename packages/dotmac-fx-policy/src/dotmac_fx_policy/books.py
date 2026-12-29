"""This module's rates as the company's rate book (`dotmac_kernel.rates`). The
application binds it where the module is composed."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.rates import DayRate, RateBook
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy.orm import Session

from dotmac_fx_policy import rates, service
from dotmac_fx_policy.contracts import Conflict
from dotmac_fx_policy.settings import BOOKS_SOURCE

_SOURCES: Final = {"by_hand": rates.MANUAL, "fetched": rates.FETCHED}


def ask(db: Session, tenant_id: UUID, currency: str, to: str, day: date) -> DayRate:
    said = str(resolve_strict(db, BOOKS_SOURCE, scope=SettingScope.tenant(tenant_id)))
    try:
        found = service.find_rate(
            db,
            scope=TenantScope(tenant_id),
            base=currency,
            quote=to,
            effective_at=datetime.combine(day, time.max, tzinfo=UTC),
            source_code=_SOURCES.get(said, ""),
        )
    except Conflict as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    except ValueError as exc:
        raise ConflictError("Check what was entered.", code="blocked") from exc
    return DayRate(found.rate, found.day, found.source_code)


BOOK: Final = RateBook(ask=ask, right="fx_policy.rate.change", module="fx_policy")
