"""The relay worker of this application, beside the web process:

    python -m app.example.start python -m app.example.relay

It hands queued events, messages among them, to their handlers. The database
roles come from the environment, as the kernel's relay reads them.
"""

from __future__ import annotations

import sys

from dotmac_kernel.messaging import relay_process


def main(argv: list[str]) -> int:
    return relay_process.main(["--assembly", "app.example.assembly:assembly", *argv])


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main(sys.argv[1:]))
