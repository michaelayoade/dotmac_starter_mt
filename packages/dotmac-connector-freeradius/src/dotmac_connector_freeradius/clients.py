"""Which equipment the sign-in server accepts, read from its own table."""

from __future__ import annotations

from dotmac_integration.spi import QueryRequest, QueryResult, QueryStatus

from dotmac_connector_freeradius.provisioning import DbFactory


class FreeRadiusClients:
    def __init__(self, *, db_factory: DbFactory) -> None:
        self._db_factory = db_factory

    def query(self, request: QueryRequest) -> QueryResult:
        if request.payload:
            return QueryResult(QueryStatus.INVALID_QUERY)
        secrets = {k: v for k, v in request.secrets.items() if isinstance(v, str)}
        try:
            found = self._db_factory(dict(request.config), secrets).list_clients()
        except Exception:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        return QueryResult(QueryStatus.SUCCEEDED, {"clients": list(found)})


__all__ = ["FreeRadiusClients"]
