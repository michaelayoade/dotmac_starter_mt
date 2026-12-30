"""Encryption of the copy that leaves the server, with `age` public keys.

`age` is the operating system's own package; nothing here is cryptography of our
own. Only public keys ("recipients") are known to the app server. The opening
key is a file named for one restore run: this module passes its path to `age`
and `age-keygen` and never reads, copies or prints it. Their error output is
dropped wherever a key file is involved, because it can quote the file.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess  # nosec B404 -- argv lists, shell=False
from pathlib import Path
from typing import Final

from .errors import PreconditionFailed
from .toolchain import require_absolute_tool

__all__ = [
    "AGE_BIN",
    "RECIPIENT",
    "fingerprint",
    "identity_fingerprints",
    "require_age",
]

AGE_BIN: Final = "/usr/bin/age"
#: A native age public key. Secret keys, ssh keys and plugins do not match.
RECIPIENT: Final = re.compile(r"age1[023456789acdefghjklmnpqrstuvwxyz]{58}")


def fingerprint(recipient: str) -> str:
    return hashlib.sha256(recipient.encode("ascii")).hexdigest()


def require_age(configured: str, *, what: str = "age") -> str:
    path = require_absolute_tool(configured, what=what)
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        raise PreconditionFailed(
            f"{what} is not installed at {path}: it is in the operating system's "
            "`age` package. Nothing is ever sent unencrypted"
        )
    return path


def identity_fingerprints(identity: Path, *, age: str, backups: Path) -> frozenset[str]:
    """The fingerprints of the public keys an opening key file belongs to."""
    keygen = require_age(str(Path(age).with_name("age-keygen")), what="age-keygen")
    try:
        info = identity.stat()
    except OSError:
        raise PreconditionFailed("the opening key file cannot be read") from None
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise PreconditionFailed(
            "the opening key must be a file only its owner can read (chmod 600)"
        )
    if identity.resolve().is_relative_to(backups.resolve()):
        raise PreconditionFailed("the opening key must not be kept beside the backups")
    done = subprocess.run(  # noqa: S603  # nosec B603 -- argv, no shell
        [keygen, "-y", str(identity)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    found = [
        line
        for line in done.stdout.decode("ascii", "replace").split()
        if RECIPIENT.fullmatch(line)
    ]
    if done.returncode != 0 or not found:
        raise PreconditionFailed("the file given is not an age opening key")
    return frozenset(fingerprint(line) for line in found)
