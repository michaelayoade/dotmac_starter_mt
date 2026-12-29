"""An in-memory router behind the connector's ``Wire``, with planted faults."""

from __future__ import annotations

import itertools

from dotmac_connector_routeros import RouterOsPlugin
from dotmac_connector_routeros.errors import Lost, NotSent, Rejected

CLOCK = {"date": "2026-12-22", "time": "12:00:00", "gmt-offset": "+01:00"}


class Router:
    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, str]]] = {}
        self.writes: list[tuple[str, str]] = []
        self._ids = itertools.count(1)
        self.put("/system/resource", version="7.24.8 (long-term)")
        self.put("/system/clock", **CLOCK)
        self.hides: set[str] = set()  # fields this login may not see
        # Faults.
        self.lose_answer = False  # the write lands, the answer does not
        self.lose_request = False  # the write never lands, the answer is lost
        self.refuse = False
        self.offline = False
        self.slow_read_back = False
        self.wrong_login = False

    def put(self, path: str, **row: str) -> str:
        row_id = f"*{next(self._ids):X}"
        self.tables.setdefault(path, []).append({".id": row_id, **row})
        return row_id

    def table(self, path: str) -> list[dict[str, str]]:
        return [dict(r) for r in self.tables.get(path, [])]

    # -- the connector seam -------------------------------------------------

    def connect(self, router) -> _Wire:
        if self.offline:
            raise NotSent("connect_failed")
        if self.wrong_login:
            raise NotSent("login_refused")
        return _Wire(self)

    def plugin(self, **options) -> RouterOsPlugin:
        return RouterOsPlugin(connector=self.connect, **options)


class _Wire:
    def __init__(self, router: Router) -> None:
        self.router = router

    def close(self) -> None:
        pass

    def rows(self, path: str, where=None) -> list[dict[str, str]]:
        if self.router.slow_read_back and self.router.writes:
            raise Lost("read_timeout")
        return [
            {k: v for k, v in row.items() if k not in self.router.hides}
            for row in self.router.table(path)
            if all(row.get(k) == v for k, v in (where or {}).items())
        ]

    def once(self, path: str, values) -> list[dict[str, str]]:
        return [{"name": values.get("interface", ""), "rx-bits-per-second": "8"}]

    def _write(self, verb: str, path: str, act) -> None:
        router = self.router
        router.writes.append((verb, path))
        if router.refuse:
            raise Rejected("router_refused")
        if router.lose_request:
            router.lose_request = False
            raise Lost("connection_lost")
        act()
        if router.lose_answer:
            router.lose_answer = False
            raise Lost("connection_lost")

    def add(self, path: str, values) -> None:
        self._write("add", path, lambda: self.router.put(path, **values))

    def set(self, path: str, row_id: str, values) -> None:
        def act() -> None:
            for row in self.router.tables[path]:
                if row[".id"] == row_id:
                    row.update(values)

        self._write("set", path, act)

    def remove(self, path: str, row_id: str) -> None:
        def act() -> None:
            table = self.router.tables[path]
            table[:] = [r for r in table if r[".id"] != row_id]

        self._write("remove", path, act)
