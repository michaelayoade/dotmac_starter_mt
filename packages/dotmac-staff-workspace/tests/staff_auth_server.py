"""Run the harness app as a real uvicorn process: `python staff_auth_server.py PORT`.

The environment (database URLs, secrets, limiter settings) is inherited from the
test run; nothing is read from a file and no password is passed in an argument.
"""

from __future__ import annotations

import sys

import conftest  # noqa: F401  (pins the kernel settings from the environment)
import staff_auth_harness
import uvicorn
from dotmac_kernel import create_app

if __name__ == "__main__":
    uvicorn.run(
        create_app(staff_auth_harness.assembly),
        host="127.0.0.1",
        port=int(sys.argv[1]),
        log_level="warning",
    )
