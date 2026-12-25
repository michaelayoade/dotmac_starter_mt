"""age encryption over the `age` command line, as streams.

This module never generates, reads or writes a key. The caller names a
recipients file (public) to encrypt and an identity file (private, custody is
the caller's) to decrypt, and both are only ever handed to `age` as paths. The
identity lives in OpenBao KV and sits in `/run` only while attended; where it
comes from is not this code's business and nothing here logs a path's content.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 -- argv lists, shell=False
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from . import errors
from .runtime import CHUNK, Drain

__all__ = ["Age"]


class Age:
    def __init__(self, binary: str = "age") -> None:
        resolved = shutil.which(binary)
        if resolved is None:
            raise errors.refuse(errors.TOOL_MISSING, f"{binary!r} is not installed")
        self._binary = resolved

    def version(self) -> str:
        done = subprocess.run(  # noqa: S603  # nosec B603 -- argv list, shell=False
            [self._binary, "--version"], capture_output=True, check=False
        )
        return done.stdout.decode("utf-8", errors="replace").strip()[:64]

    def encrypt_process(
        self, recipient: str, out: IO[bytes] | int
    ) -> subprocess.Popen[bytes]:
        """`age -r <recipient>` reading stdin, writing ciphertext to `out`.

        The ALREADY-VALIDATED public recipient is passed by value, so no file is
        re-opened between its check and its use."""
        return subprocess.Popen(  # noqa: S603  # nosec B603 -- argv list, shell=False
            [self._binary, "-r", recipient],
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=subprocess.PIPE,
        )

    def encrypt_bytes(self, data: bytes, recipient: str, out_path: Path) -> None:
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                process = self.encrypt_process(recipient, handle)
                assert process.stdin is not None and process.stderr is not None  # nosec B101
                drain = Drain(process.stderr)
                try:
                    process.stdin.write(data)
                finally:
                    process.stdin.close()
                status = process.wait()
                drain.text()
        except BaseException:
            out_path.unlink(missing_ok=True)
            raise
        if status != 0:
            out_path.unlink(missing_ok=True)
            raise errors.refuse(errors.AGE_FAILED, f"age encryption exited {status}")

    def decrypt_process(
        self, identity_file: Path, ciphertext: IO[bytes]
    ) -> subprocess.Popen[bytes]:
        """`age -d -i <identity>` reading ciphertext, plaintext on stdout."""
        return subprocess.Popen(  # noqa: S603  # nosec B603 -- argv list, shell=False
            [self._binary, "-d", "-i", str(identity_file)],
            stdin=ciphertext,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def decrypt_chunks(
        self, identity_file: Path, ciphertext_path: Path
    ) -> Iterator[bytes]:
        """Stream the plaintext. Raises after the last chunk if age failed."""
        with ciphertext_path.open("rb") as source:
            process = self.decrypt_process(identity_file, source)
            assert process.stdout is not None and process.stderr is not None  # nosec B101
            drain = Drain(process.stderr)
            try:
                while True:
                    chunk = process.stdout.read(CHUNK)
                    if not chunk:
                        break
                    yield chunk
            finally:
                process.stdout.close()
                status = process.wait()
                drain.text()
            if status != 0:
                raise errors.refuse(
                    errors.AGE_FAILED, f"age decryption exited {status}"
                )

    def decrypt_bytes(self, identity_file: Path, ciphertext_path: Path) -> bytes:
        return b"".join(self.decrypt_chunks(identity_file, ciphertext_path))
