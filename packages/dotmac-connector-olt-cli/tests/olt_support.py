"""An OLT stand-in that replays the device-cli corpus, and request builders."""

from __future__ import annotations

import tomllib
from pathlib import Path
from uuid import uuid4

from dotmac_connector_olt_cli import OltCliPlugin
from dotmac_device_cli.testing import FakeClock, InMemoryLockBackend, ReplayChannel
from dotmac_integration.spi import QueryRequest, QueryResult

CORPUS = (
    Path(__file__).resolve().parents[2] / "dotmac-device-cli/tests/transcripts/huawei"
)
ADDRESS = "192.0.2.20"
CONFIG = {
    "address": ADDRESS,
    "username": "operator",
    "host_key": "ssh-rsa AAAAexample",
    "vendor": "huawei",
    "model": "MA5800-X2",
    "firmware": "V100R019C00",
    "limiter_key": "device-one",
    "_network_targets": [
        {"cidr": "192.0.2.0/24", "protocol": "tcp", "first_port": 22, "last_port": 22}
    ],
}
SECRETS = {"olt_password": "not-a-real-password"}
MODES = {
    "config\n": "lab-olt(config)#",
    "interface gpon 0/2\n": "lab-olt(config-if-gpon-0/2)#",
}


def reply(case: str) -> str:
    return (CORPUS / f"{case}.txt").read_bytes().decode()


def meta(case: str) -> dict[str, object]:
    return tomllib.loads((CORPUS / f"{case}.meta.toml").read_text())


class Device:
    """``replies``: command prefix -> corpus case or literal reply text."""

    def __init__(self, replies: dict[str, str], *, clock: FakeClock) -> None:
        self.replies = replies
        self.clock = clock
        self.logins: list[dict[str, object]] = []
        self.closed = 0
        self.channels: list[ReplayChannel] = []

    def __call__(self, **login: object):
        self.logins.append(login)
        channel = _Channel(self.clock, modes=dict(MODES), table=self.replies)
        self.channels.append(channel)

        def close() -> None:
            self.closed += 1

        return channel, close

    @property
    def commands(self) -> list[str]:
        return [
            line.strip()
            for channel in self.channels
            for line in channel.sent
            if line.startswith("display")
        ]


class _Channel(ReplayChannel):
    def __init__(self, clock, *, modes, table) -> None:
        super().__init__(clock, modes=modes)
        self.table = table

    def send(self, data: str) -> int:
        for prefix, text in self.table.items():
            if data.startswith(prefix):
                if "{command}" in text:
                    text = text.replace("{command}", data.rstrip("\n"))
                self.replies = {data: text}
        return super().send(data)


def build(replies: dict[str, str], backend: InMemoryLockBackend | None = None):
    clock = FakeClock()
    device = Device(replies, clock=clock)
    backend = backend or InMemoryLockBackend()
    plugin = OltCliPlugin(backend.store, opener=device, clock=clock)
    return plugin, device, backend


def ask(
    plugin, capability: str, payload: dict[str, object], *, config=None, secrets=None
) -> QueryResult:
    request = QueryRequest(
        installation_id=uuid4(),
        capability_id=capability,
        payload=payload,
        config=CONFIG if config is None else config,
        secrets=SECRETS if secrets is None else secrets,
    )
    return plugin.request_handler_for(capability).query(request)
