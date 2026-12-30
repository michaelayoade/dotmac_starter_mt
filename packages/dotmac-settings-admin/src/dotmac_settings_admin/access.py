"""Who may see and change which setting, enforced where the work is done.

A setting on a page is read with the field's own read permission (or its page's)
and changed with the field's own manage permission (or its page's); a setting on
no page needs the settings area's general read / manage. Who may change a field
also sees it, where the field guards its saver or names its own manage permission
and no read permission (`rights_of`). The `personal` area is nobody's but its
person's and is never reachable here. The service layer asks this on EVERY road
(page, API, import, export, restore). Deciding a waiting proposal asks
`may_decide` instead, at the time of deciding.

An `Actor` with no `access` is a system actor (a seed, a command line): it is not
restricted per field. Every HTTP road builds one with `access_from`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.settings_models import PERSONAL_DOMAIN
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageRegistry,
    SettingsPageSpec,
)

READ = "settings_admin.read"
MANAGE = "settings_admin.manage"
APPROVE = "settings_admin.approve"


def rights_of(
    page: SettingsPageSpec, field: SettingsField
) -> tuple[tuple[str, ...], str]:
    """``(rights of which any one shows the field, right that changes it)``."""
    change = MANAGE if field.guards else field.manage or page.manage or MANAGE
    see = field.read or page.read or READ
    if (field.guards or field.manage) and not field.read and change != see:
        return (see, change), change
    return (see,), change


@dataclass(frozen=True, slots=True)
class Access:
    registry: SettingsPageRegistry | None
    can: Callable[[str], bool]

    def _codes(self, area: str, key: str) -> tuple[tuple[str, ...], str]:
        page = self.registry.page_of(area, key) if self.registry else None
        if page is None:
            return (READ,), MANAGE
        field = next(f for f in page.fields if f.ref == (area, key))
        return rights_of(page, field)

    def may_read(self, area: str, key: str) -> bool:
        if area == str(PERSONAL_DOMAIN):
            return False
        return any(self.can(code) for code in self._codes(area, key)[0])

    def may_manage(self, area: str, key: str) -> bool:
        if area == str(PERSONAL_DOMAIN):
            return False
        return bool(self.can(self._codes(area, key)[1]))

    def may_decide(self, area: str, key: str) -> bool:
        """Approve or reject a waiting proposal, whoever's page the setting is on."""
        if area == str(PERSONAL_DOMAIN):
            return False
        return bool(self.can(APPROVE))


def require_read(access: Access | None, area: str, key: str) -> None:
    if access is not None and not access.may_read(area, key):
        raise ForbiddenError("You may not see this setting.")


def require_manage(access: Access | None, area: str, key: str) -> None:
    if access is not None and not access.may_manage(area, key):
        raise ForbiddenError("You may not change this setting.")


def require_decide(access: Access | None, area: str, key: str) -> None:
    if access is not None and not access.may_decide(area, key):
        raise ForbiddenError("You may not decide on a change of this setting.")


def access_from(request: Any, db: Any, tenant: Any, party: Any) -> Access:
    """The access of one signed-in person, over the app's declared pages."""
    from dotmac_kernel.deps import authorize_party

    return Access(
        getattr(request.app.state, "settings_page_registry", None),
        lambda code: bool(authorize_party(db, tenant=tenant, party=party, code=code)),
    )
