"""The job runner of this application, beside the web process:
``python -m example_control.jobs``. Automations, mail and copying run only here."""

from __future__ import annotations

import sys

from dotmac_durable_timers import installed

if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(
        installed.main(
            "example_control.assembly:assembly", "example_control_company", sys.argv[1:]
        )
    )
