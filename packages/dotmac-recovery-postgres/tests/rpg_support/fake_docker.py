"""An in-memory docker: records every argv and answers the few verbs used."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from typing import Any


class FakeProc:
    """Just enough Popen for `communicate()` callers."""

    def __init__(self, out: bytes = b"", err: bytes = b"", returncode: int = 0) -> None:
        self._out, self._err = out, err
        self.returncode = returncode
        self.stdin = None
        self.stdout = None
        self.stderr = None

    def communicate(self, data: bytes | None = None) -> tuple[bytes, bytes]:
        return self._out, self._err

    def wait(self) -> int:
        return self.returncode

    def poll(self) -> int:
        return self.returncode


class FakeDocker:
    def __init__(self, *, local_images: set[str] | None = None) -> None:
        self.argvs: list[list[str]] = []
        self.exec_argvs: list[list[str]] = []
        self.env_file_text: dict[str, str] = {}
        self.containers: dict[str, list[str]] = {}
        self.volumes: set[str] = set()
        self.local_images = local_images if local_images is not None else set()
        self.major = "160002"
        self.fail_run_for: str | None = None

    # the docker CLI (`Runner`)
    def runner(
        self, argv: Sequence[str], data: bytes | None
    ) -> subprocess.CompletedProcess[bytes]:
        args = list(argv[1:])  # drop the binary
        self.argvs.append(args)
        out, err, code = b"", b"", 0
        if args[:2] == ["image", "inspect"]:
            ref = args[-1]
            if ref in self.local_images:
                out = (
                    ref if ref.startswith("sha256:") else "sha256:" + "c" * 64
                ).encode()
            else:
                code, err = 1, b"No such image"
        elif args[0] == "volume" and args[1] == "create":
            self.volumes.add(args[-1])
        elif args[0] == "volume" and args[1] == "rm":
            self.volumes.discard(args[-1])
        elif args[0] == "run":
            name = args[args.index("--name") + 1]
            if self.fail_run_for and name.endswith(self.fail_run_for):
                code, err = 1, b"boom"
            else:
                self.containers[name] = args
                path = args[args.index("--env-file") + 1]
                try:
                    with open(path, encoding="utf-8") as handle:
                        self.env_file_text[name] = handle.read()
                except OSError:
                    pass
                out = b"containerid"
        elif args[0] == "rm":
            self.containers.pop(args[-1], None)
        elif args[0] == "inspect":
            out = b"true" if args[-1] in self.containers else b"false"
        elif args[0] == "logs":
            err = b"PostgreSQL init process complete; ready for start up.\n"
        elif args[0] == "ps":
            out = "\n".join(self.containers).encode()
        elif args[:2] == ["volume", "ls"]:
            out = "\n".join(sorted(self.volumes)).encode()
        elif args[:2] == ["network", "ls"]:
            out = b""
        return subprocess.CompletedProcess(argv, code, out, err)

    # `docker exec` (the `popen` the guarded exec uses)
    def popen(self, argv: Sequence[str], **kwargs: Any) -> FakeProc:
        args = list(argv[1:])
        self.exec_argvs.append(args)
        tool = args[args.index(self._container_of(args)) + 1]
        if tool == "pg_isready":
            return FakeProc()
        if tool == "psql":
            return FakeProc(out=self.major.encode() + b"\n")
        return FakeProc()

    @staticmethod
    def _container_of(args: list[str]) -> str:
        for item in args[1:]:
            if item.startswith("dr-rehearsal-"):
                return item
        raise AssertionError(args)

    def created(self) -> list[str]:
        return [a[a.index("--name") + 1] for a in self.argvs if a and a[0] == "run"]
