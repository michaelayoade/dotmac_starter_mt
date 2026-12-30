"""The relay worker of this application, beside the web process:
``python -m example_control.relay``. It hands queued events, messages among
them, to their handlers."""

from __future__ import annotations

import sys

from dotmac_kernel.messaging import relay_process

if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(
        relay_process.main(
            ["--assembly", "example_control.assembly:assembly", *sys.argv[1:]]
        )
    )
