"""Signed backup orders for tests: a throwaway key made while the test runs,
and the trust files redirected into the test's own folder. Never a real key."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_deployment_foundation import (
    backup_offsite,
    backup_order,
    cli,
    dataset_backup,
    dataset_rehearsal,
)
from dotmac_deployment_foundation.errors import DeploymentFoundationError
from dotmac_deployment_foundation.spec import load_backup

KEYGEN = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
DAY = 86400


def stamp(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


@dataclass(frozen=True)
class Key:
    path: Path

    @property
    def public(self) -> str:
        """`ssh-ed25519 BLOB`."""
        return " ".join(self.path.with_suffix(".pub").read_text().split()[:2])


def new_key(folder: Path, name: str) -> Key:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    subprocess.run(  # noqa: S603  # nosec B603
        [KEYGEN, "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True
    )
    return Key(path)


class Orders:
    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder = folder
        self.key = new_key(folder / "keys", "main")
        self.trust = folder / "trust"
        self.spent = folder / "spent"
        self.trust.mkdir(mode=0o755)
        self.enrol(self.key)
        self.revoke()
        monkeypatch.setattr(backup_order, "TRUST_DIR", self.trust)
        monkeypatch.setattr(backup_order, "SPENT_DIR", self.spent)
        monkeypatch.setattr(backup_order, "TRUSTED_UID", os.getuid())
        monkeypatch.setattr(backup_order, "SSH_KEYGEN", KEYGEN)
        self._made = 0

    def _trust_file(self, name: str, lines: list[str]) -> None:
        path = self.trust / name
        path.write_text("".join(f"{line}\n" for line in lines))
        path.chmod(0o644)

    def enrol(self, *keys: Key, namespace: str = "dotmac-backup-order") -> None:
        self._trust_file(
            "allowed_signers",
            [f'backup-order namespaces="{namespace}" {k.public}' for k in keys],
        )

    def revoke(self, *keys: Key) -> None:
        self._trust_file("revoked_keys", [k.public for k in keys])

    def document(self, kind: str = "standing", **changes: Any) -> dict[str, Any]:
        self._made += 1
        now = time.time()
        document: dict[str, Any] = {
            "schema": "dotmac.backup-order/1",
            "order_id": f"test-{self._made}",
            "kind": kind,
            "product": "shop",
            "environment": "test",
            "not_before": stamp(now - 600),
            "not_after": stamp(now + (90 * DAY if kind == "standing" else 3600)),
        }
        if kind == "restore":
            document |= {"server": "222", "runs": {"primary": "primary_1"}}
        return document | changes

    def sign(
        self,
        document: dict[str, Any] | str,
        *,
        key: Key | None = None,
        namespace: str = "dotmac-backup-order",
    ) -> str:
        self._made += 1
        path = self.folder / f"order-{self._made}.json"
        text = document if isinstance(document, str) else json.dumps(document)
        path.write_text(text)
        subprocess.run(  # noqa: S603  # nosec B603
            [
                KEYGEN, "-q", "-Y", "sign", "-f", str((key or self.key).path),
                "-n", namespace, str(path),
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
        return str(path)

    def signed(self, kind: str = "standing", **changes: Any) -> str:
        return self.sign(self.document(kind, **changes))


COMMANDS = ("backup-run", "backup-rehearse", "backup-restore")


class Signing:
    """What the owner does between `--list` and `--execute`, for tests that are
    about the backup itself: put a good order behind every `--execute`. That an
    order is needed, and what a bad one does, is `test_foundation_backup_order`.
    """

    def __init__(self, orders: Orders) -> None:
        self.orders = orders

    def arguments(self, argv: list[str]) -> list[str]:
        if "--execute" not in argv or "--authorization" in argv:
            return argv
        args = cli.build_parser().parse_args(argv)
        if args.command not in COMMANDS:
            return argv
        document = load_backup(args.descriptor)
        named: dict[str, Any] = {
            "product": document.product,
            "environment": args.environment or document.environment,
        }
        kind = "standing"
        if args.command == "backup-restore":
            kind = "restore"
            named |= self._restore(args, document, named["environment"])
        return [*argv, "--authorization", self.orders.signed(kind, **named)]

    def _restore(self, args: Any, document: Any, environment: str) -> dict[str, Any]:
        """The newest run without a hold of each dataset (or the one asked for),
        and the server the target says it is. What cannot be found out is named
        as nothing real, so that the command's own refusal is what is seen."""
        datasets = [
            d
            for d in document.datasets
            if d.server is not None and args.dataset in (None, d.code)
        ]
        runs = {
            d.code: args.run or self._newest(args, d, environment) for d in datasets
        }
        servers = set()
        with tempfile.TemporaryFile() as log:
            for dataset in datasets:
                try:
                    servers.add(
                        dataset_rehearsal.server_identity(
                            dataset.server,
                            dataset.kind,
                            cli._backup_docker(args),
                            log,
                            args.timeout_seconds,
                        )
                    )
                except (DeploymentFoundationError, OSError):
                    pass
        assert len(servers) <= 1, "one order names one server; sign one per server"
        return {
            "runs": runs or {"none": "none"},
            "server": servers.pop() if servers else "0",
        }

    def _newest(self, args: Any, dataset: Any, environment: str) -> str:
        product = load_backup(args.descriptor).product
        try:
            if args.from_offsite:
                offsite = backup_offsite.offsite_for(
                    dataset,
                    product=product,
                    environment=environment,
                    restore=True,
                )
                assert offsite is not None
                with tempfile.TemporaryFile() as log:
                    files = offsite.listing(log)[1]
                    found = {
                        name: json.loads(offsite.read(name, log))
                        for name in files
                        if name.endswith(dataset_backup.MANIFEST_SUFFIX)
                    }
            else:
                root = Path(args.root) if args.root else dataset_backup.DEFAULT_ROOT
                folder = dataset_backup.dataset_folder(
                    root, environment, product, dataset.code
                )
                found = {p.name: m for p, m in dataset_backup.manifests(folder)}
            return dataset_rehearsal._choose(found.items(), None, "", "")[0]
        except (DeploymentFoundationError, OSError, ValueError, KeyError):
            return "none"

    def restore_order(
        self, datasets: Any, *, product: str, environment: str, root: Path, docker: Any
    ) -> backup_order.BackupOrder:
        """For a test that calls `restore()` itself."""
        args = SimpleNamespace(run=None, from_offsite=False, root=str(root))
        runs, servers = {}, set()
        with tempfile.TemporaryFile() as log:
            for dataset in datasets:
                folder = dataset_backup.dataset_folder(
                    root, environment, product, dataset.code
                )
                found = {p.name: m for p, m in dataset_backup.manifests(folder)}
                runs[dataset.code] = dataset_rehearsal._choose(
                    found.items(), args.run, "", ""
                )[0]
                servers.add(
                    dataset_rehearsal.server_identity(
                        dataset.server, dataset.kind, docker, log, 60
                    )
                )
        path = self.orders.signed(
            "restore",
            product=product,
            environment=environment,
            runs=runs,
            server=servers.pop(),
        )
        return backup_order.load_order(
            path, kind="restore", product=product, environment=environment
        )
