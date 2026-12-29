"""The ERP's job runner, beside the web program:

    python -m app.erp.start python -m app.erp.jobs

Automations, mail and reading other applications run only here. The arguments
are the runner's.
"""

from __future__ import annotations

import sys

from dotmac_durable_timers import installed

if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(installed.main("app.erp.assembly:assembly", "dotmac_erp", sys.argv[1:]))
