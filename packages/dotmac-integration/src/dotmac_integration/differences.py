"""The records two applications hold differently, listed one by one.

When the comparison of a copied list says "Differs" and the connection has the
capability to list the other side's ids, that list is read whole and set beside
what was taken in here. Only ids and versions are kept. Nothing is changed on
either side: "Read again" on the connection takes in what is missing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.display import company_zone
from dotmac_kernel.lists import ListContext, ListSpec
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

from dotmac_integration import checks, connections, copying
from dotmac_integration.planes import receipts

KEYS_CAPABILITY: Final = "app.feed.keys.v1"
#: A comparison older than this asked for its list already, or nobody could.
_FRESH: Final = timedelta(minutes=30)
_CODE: Final = "integration.differences"


def _last(db: Any, installation: Any, flow: Any, *, answered: bool) -> Any:
    found = checks.TenantValueCheck
    query = sa.select(found).where(
        found.tenant_id == installation.tenant_id,
        found.capability_id == KEYS_CAPABILITY,
        found.record_id == str(installation.id),
        found.field == flow.resource,
    )
    if answered:
        query = query.where(found.status == checks.ANSWERED)
    return db.execute(
        query.order_by(found.asked_at.desc()).limit(1)
    ).scalar_one_or_none()


def ask_where_differs(db: Any, tenant_id: UUID) -> int:
    """Ask for the other side's ids where a fresh comparison found a
    difference; how many were asked."""
    now = datetime.now(UTC)
    asked = 0
    for installation in connections.listed(db, tenant_id):
        if (
            installation.state != "enabled"
            or KEYS_CAPABILITY not in connections.capabilities_of(db, installation)
        ):
            continue
        for flow in copying._flows(db, installation):
            compared = copying._last_asked(db, installation, flow)
            if compared is None or copying._aware(compared.asked_at) < now - _FRESH:
                continue
            before = _last(db, installation, flow, answered=False)
            if before is not None and copying._aware(before.asked_at) >= copying._aware(
                compared.asked_at
            ):
                continue
            found = copying.comparison(db, installation, flow)
            if found is None or found["tone"] != "warning":
                continue
            # an earlier list's ids aren't kept beside the new one
            held = checks.TenantValueCheck
            db.execute(
                sa.update(held)
                .where(
                    held.tenant_id == tenant_id,
                    held.capability_id == KEYS_CAPABILITY,
                    held.record_id == str(installation.id),
                    held.field == flow.resource,
                )
                .values(answer=None)
            )
            checks.ask_list(
                db,
                tenant_id=tenant_id,
                capability_id=KEYS_CAPABILITY,
                asked_by=checks.SCHEDULE,
                connection_id=installation.id,
                field=flow.resource,
                question={"resource": flow.resource},
            )
            asked += 1
    return asked


def _taken(db: Any, installation: Any, flow: Any) -> dict[str, tuple[int, datetime]]:
    """The latest version of every record taken in, and when it was changed."""
    tenant_id = installation.tenant_id
    inbox = receipts(tenant_id)
    latest: dict[str, tuple[int, datetime]] = {}
    for payload in db.execute(
        sa.select(inbox.payload_json).where(
            inbox.tenant_id == tenant_id,
            inbox.installation_id == installation.id,
            inbox.job_key == flow.resource,
            inbox.state == "processed",
        )
    ).scalars():
        if not isinstance(payload, Mapping) or "version" not in payload:
            continue
        record, version = str(payload["id"]), int(payload["version"])
        if record not in latest or version > latest[record][0]:
            latest[record] = (version, copying._moment(payload["updated_at"]))
    return latest


def differing(
    theirs: Sequence[Mapping[str, Any]],
    ours: Mapping[str, tuple[int, datetime]],
    *,
    asked_at: datetime,
    complete: bool,
) -> list[tuple[str, str, str, str]]:
    """``(record id, version there, version here, what)`` for each difference.
    What changed here after the list was asked for is left for the next time;
    a list not read whole says nothing about what is missing there."""
    said = {str(one["id"]): (int(one["version"]), one["deleted"]) for one in theirs}
    rows: list[tuple[str, str, str, str]] = []
    for record, (version, deleted) in said.items():
        held = ours.get(record)
        if held is None:
            if not deleted:
                rows.append((record, str(version), "", "Not here"))
        elif held[0] != version and held[1] <= asked_at:
            word = "Older here" if held[0] < version else "Newer here"
            rows.append((record, str(version), str(held[0]), word))
    if complete:
        rows.extend(
            (record, "", str(version), "Not there")
            for record, (version, moment) in ours.items()
            if record not in said and moment <= asked_at
        )
    else:
        rows.append(("", "", "", "The other list was too long to read whole"))
    return sorted(rows)


class _Differences:
    permissions: frozenset[str] = frozenset()

    def _all(self, ctx: ListContext) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for installation in connections.listed(ctx.db, ctx.tenant_id):
            for flow in copying._flows(ctx.db, installation):
                check = _last(ctx.db, installation, flow, answered=True)
                if check is None or not check.answer:
                    continue
                found = differing(
                    check.answer.get("records", ()),
                    _taken(ctx.db, installation, flow),
                    asked_at=copying._aware(check.asked_at),
                    complete=check.answer.get("complete") is True,
                )
                rows.extend(
                    {
                        "id": f"{installation.id}:{flow.code}:{record}",
                        "connection": installation.name,
                        "list": flow.label.fallback,
                        "record": record,
                        "there": there,
                        "here": here,
                        "what": what,
                        "as_at": check.asked_at.astimezone(
                            company_zone(ctx.db, ctx.tenant_id)
                        ).strftime("%Y-%m-%d %H:%M"),
                    }
                    for record, there, here, what in found
                )
        return rows

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._all(ctx)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._all(ctx))

    def rows(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[Any]:
        return self._all(ctx)[:limit]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self._all(ctx)[:limit]]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in self._all(ctx) if row["id"] in ids}


def _column(key: str, label: str) -> ColumnSpec:
    name = LocalizedText(f"{_CODE}.col.{key}", label)
    return ColumnSpec(key, name, True, priority=1, sortable=key == "connection")


DIFFERENCES_COLUMNS: Final = ColumnCatalogueSpec(
    _CODE,
    (
        _column("connection", "Connection"),
        _column("list", "List"),
        _column("record", "Record there"),
        _column("there", "Version there"),
        _column("here", "Version here"),
        _column("what", "Difference"),
        _column("as_at", "Read at (UTC)"),
    ),
    default_sort="connection",
    default_direction="asc",
    page_size=25,
    page_sizes=(25,),
)
DIFFERENCES_LIST: Final = ListSpec(
    code=_CODE,
    title=LocalizedText("integration.differences.title", "Differing records"),
    route="differences",
    read="integration.connections.read",
    columns=_CODE,
    reader=_Differences(),
)

__all__ = [
    "DIFFERENCES_COLUMNS",
    "DIFFERENCES_LIST",
    "KEYS_CAPABILITY",
    "ask_where_differs",
    "differing",
]
