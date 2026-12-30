"""An application's relay, beside the web program:

    python -m app.frame.start app.erp python -m app.frame.relay app.erp

It hands queued events, messages among them, to their handlers. The database
logins come from the environment, as the kernel's relay reads them.
"""

from __future__ import annotations

import sys

from dotmac_kernel.logging import setup_logging
from dotmac_kernel.messaging import relay_process

from app.frame.application import application_of


def main(argv: list[str]) -> int:
    setup_logging()
    package, *rest = argv
    return relay_process.main(["--assembly", application_of(package).assembly, *rest])


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main(sys.argv[1:]))
