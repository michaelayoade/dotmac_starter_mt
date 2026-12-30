"""An application's job runner, beside the web program:

    python -m app.frame.start app.erp python -m app.frame.jobs app.erp

Jobs, automations and mail run only here. What follows the application is the
runner's.
"""

from __future__ import annotations

import sys

from dotmac_durable_timers import installed
from dotmac_kernel.logging import setup_logging

from app.frame.application import application_of


def main(argv: list[str]) -> int:
    setup_logging()
    package, *rest = argv
    application = application_of(package)
    return installed.main(application.assembly, application.name, rest)


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main(sys.argv[1:]))
