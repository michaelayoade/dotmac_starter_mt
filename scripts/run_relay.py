#!/usr/bin/env python
"""Outbox relay entrypoint: `dotmac_kernel.messaging.relay_process`.

Kept so the old path still starts the relay. It now requires `--assembly
package.module:attr` and no longer marks events delivered with a logging
transport.

Usage:
  RELAY_DISPATCHER_DATABASE_URL=postgresql+psycopg://outbox_dispatcher@host/db \
  DATABASE_URL=postgresql+psycopg://app_user:...@host/db \
  poetry run python scripts/run_relay.py --assembly package.module:attr
"""

from __future__ import annotations

from dotmac_kernel.messaging.relay_process import main

if __name__ == "__main__":
    raise SystemExit(main())
