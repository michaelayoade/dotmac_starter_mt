"""A `Docker` that answers the dataset capture from memory. No daemon."""

from __future__ import annotations

import json

from dotmac_deployment_foundation import dataset_backup
from dotmac_deployment_foundation.dataset_backup import Docker

PAYLOAD = b"made-up custom-format dump\n" * 4000


class FakeDocker(Docker):
    def __init__(self, *, fail: str = "") -> None:
        super().__init__("/usr/bin/docker")
        object.__setattr__(self, "fail", fail)
        object.__setattr__(self, "argvs", [])

    def run(self, argv, *, what, log, seconds, stdin=None, sink=None):  # type: ignore[no-untyped-def, override]
        self.argvs.append(list(argv))  # type: ignore[attr-defined]
        if what == self.fail:  # type: ignore[attr-defined]
            log.write(b"pg_dump: error: connection refused\n")
            raise dataset_backup._ToolFailed(what, 1)
        if sink is not None:
            sink(self._answer(argv))

    @staticmethod
    def _answer(argv: list[str]) -> bytes:
        if "pg_dumpall" in argv:
            return b"CREATE ROLE postgres;\n"
        if "pg_dump" in argv:
            return PAYLOAD
        if "image" in argv:
            return json.dumps([{"Id": "sha256:" + "1" * 64}]).encode()
        if argv[1] == "ps":
            return b"postgres:16\n"
        if argv[-1] == dataset_backup._FACTS_SQL:
            return json.dumps(
                {
                    "system_identifier": "1",
                    "database_bytes": 1000,
                    "server_version": "16",
                    "administrator": "postgres",
                    "databases": ["example"],
                    "custom_settings": [],
                    "tablespaces": 0,
                    "passwords_in_objects": 0,
                    "app_keys": False,
                }
            ).encode()
        if argv[-1] == dataset_backup.CATALOGUE_SQL:
            return b"role|postgres\n"
        return b""
