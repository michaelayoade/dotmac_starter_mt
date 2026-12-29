"""`age` for the backup tests: Debian's own package, run in a container.

Build the image once:

    printf 'FROM debian:bookworm-slim\\nRUN apt-get update && apt-get install -y \\
    --no-install-recommends age && rm -rf /var/lib/apt/lists/*\\n' \\
    | docker build -t dmbk-test-age:bookworm -

`age` and `age-keygen` are small programs that run it, so the code under test
starts them like the real ones. All keys are made here and thrown away.
"""

from __future__ import annotations

import functools
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

IMAGE = "dmbk-test-age:bookworm"
DOCKER = shutil.which("docker") or ""

_PROGRAM = """#!{python}
import os, sys
mounts = []
for item in sys.argv[1:]:
    if os.path.isfile(item):
        mounts += ["-v", f"{{item}}:{{item}}:ro"]
os.execv({docker!r}, [{docker!r}, "run", "--rm", "-i", "--network", "none",
    "--pull", "never", *mounts, {image!r}, {name!r}, *sys.argv[1:]])
"""


@functools.cache
def available() -> bool:
    if not DOCKER:
        return False
    found = subprocess.run(  # noqa: S603  # nosec B603
        [DOCKER, "image", "inspect", IMAGE], capture_output=True, check=False
    )
    return found.returncode == 0


@dataclass(frozen=True)
class Key:
    identity: Path
    recipient: str


@dataclass(frozen=True)
class Age:
    age: str
    main: Key
    spare: Key
    other: Key

    @property
    def setting(self) -> str:
        """The line of a dataset that names both of the owner's keys."""
        both = f'"{self.main.recipient}", "{self.spare.recipient}"'
        return f"offsite_recipients = [{both}]\n"


@functools.cache
def tools() -> Age:
    folder = Path(tempfile.mkdtemp(prefix="dmbk-age-")).resolve()
    for name in ("age", "age-keygen"):
        program = folder / name
        program.write_text(
            _PROGRAM.format(
                python=sys.executable, docker=DOCKER, image=IMAGE, name=name
            )
        )
        program.chmod(0o700)

    def keygen(name: str) -> Key:
        made = subprocess.run(  # noqa: S603  # nosec B603
            [str(folder / "age-keygen")], capture_output=True, text=True, check=True
        )
        identity = folder / f"{name}.key"
        identity.write_text(made.stdout)
        identity.chmod(0o600)
        public = next(
            line.split()[-1]
            for line in made.stdout.splitlines()
            if line.startswith("# public key:")
        )
        return Key(identity, public)

    return Age(str(folder / "age"), keygen("main"), keygen("spare"), keygen("other"))
