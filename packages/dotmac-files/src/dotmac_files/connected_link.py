"""Files may also be kept in the bucket chosen on the connections page: brought
when files and integration both run. The application's own storage stays the
default; the files setting names the bucket. With the bucket named and no
connection, an upload is refused: nothing falls back to another storage."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_integration.live import STORAGE, live_client, live_client_of
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.session_runtime import resolve_database_runtime

from dotmac_files.cleanup import add_storage
from dotmac_files.connected import ConnectedStorageProvider
from dotmac_files.models import TenantFilePlace


def _bucket(tenant_id: UUID) -> Any:
    with resolve_database_runtime().tenant_session(tenant_id) as db:
        return live_client(db, tenant_id, STORAGE).client


class _Places:
    def client(self, tenant_id: UUID, key: str) -> tuple[UUID, Any]:
        with resolve_database_runtime().tenant_session(tenant_id) as db:
            kept = db.scalar(
                sa.select(TenantFilePlace.connection_id).where(
                    TenantFilePlace.tenant_id == tenant_id,
                    TenantFilePlace.storage_key == key,
                )
            )
            live = (
                live_client(db, tenant_id, STORAGE)
                if kept is None
                else live_client_of(db, tenant_id, STORAGE, kept)
            )
            return live.connection_id, live.client

    def keep(self, tenant_id: UUID, key: str, connection_id: UUID) -> None:
        with resolve_database_runtime().tenant_session(tenant_id) as db:
            kept = sa.select(TenantFilePlace.id).where(
                TenantFilePlace.tenant_id == tenant_id,
                TenantFilePlace.storage_key == key,
            )
            if db.scalar(kept) is None:
                db.add(
                    TenantFilePlace(
                        tenant_id=tenant_id,
                        storage_key=key,
                        connection_id=connection_id,
                    )
                )

    def forget(self, tenant_id: UUID, key: str) -> None:
        with resolve_database_runtime().tenant_session(tenant_id) as db:
            db.execute(
                sa.delete(TenantFilePlace).where(
                    TenantFilePlace.tenant_id == tenant_id,
                    TenantFilePlace.storage_key == key,
                )
            )


class _Held:
    """Asked before a connection's settings are changed or it is retired."""

    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]:
        found = db.scalar(
            sa.select(sa.func.count())
            .select_from(TenantFilePlace)
            .where(
                TenantFilePlace.tenant_id == tenant_id,
                TenantFilePlace.connection_id == connection_id,
            )
        )
        # the keys may be replaced; the bucket and its address may not
        return [("files kept on it", int(found or 0), "place")]


add_storage(ConnectedStorageProvider(_bucket, places=_Places()))

module = ModuleManifest(
    code="files_connected",
    version="0.1.0",
    joins=("files", "integration"),
    effects=("none",),
    contributions=(
        Contribution("integration.connection_uses", Partner("files", _Held())),
    ),
)

__all__ = ["module"]
