"""The job runner of this application, beside the web process:

    python -m app.example.start python -m app.example.jobs

Automations, mail and copying run only here. The arguments are the runner's.
"""

from __future__ import annotations

import sys

from dotmac_durable_timers import installed

if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(
        installed.main("app.example.assembly:assembly", "example_company", sys.argv[1:])
    )
