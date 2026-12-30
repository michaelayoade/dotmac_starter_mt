"""A tiny app for the real-server freeze test (F1). Not collected as tests.

Runs under uvicorn with `SAVE_TIMING_APP_URL` pointing at a throwaway role and
`SAVE_TIMING_SCHEMA` at its private schema. Uses the kernel's own session
dependency, so the commit timing under test is the kernel's.
"""

from __future__ import annotations

import os
import time

import anyio
import anyio.to_thread
from dotmac_kernel import deps, request_sessions
from dotmac_kernel.session_runtime import DatabaseRuntime
from fastapi import Depends, FastAPI
from sqlalchemy import create_engine, text

_engine = create_engine(
    os.environ["SAVE_TIMING_APP_URL"],
    future=True,
    pool_size=60,
    connect_args={"options": f"-c search_path={os.environ['SAVE_TIMING_SCHEMA']}"},
)
_runtime = DatabaseRuntime(engine=_engine)
deps.resolve_database_runtime = lambda: _runtime  # type: ignore[assignment]

PAUSE_SECONDS = float(os.environ.get("SAVE_TIMING_PAUSE", "1.5"))
_BUMP = text("UPDATE hot SET n = n + 1 WHERE id = 1")

if os.environ.get("SAVE_TIMING_MUTATE") == "shared_limiter":
    # Mutation: make the commit use the shared worker threads, as a version
    # without the private one-slot limiter would. F3 must catch this.
    request_sessions.anyio = type(  # type: ignore[assignment]
        "Mutated",
        (),
        {
            "CapacityLimiter": staticmethod(
                lambda _n: anyio.to_thread.current_default_thread_limiter()
            ),
            "to_thread": anyio.to_thread,
        },
    )

app = FastAPI()


@app.get("/health")
async def health() -> dict[str, bool]:
    return {"ok": True}


@app.post("/one")
def one(db=Depends(deps.get_db)) -> dict[str, bool]:
    """Take the row lock, then keep working until just before the commit."""
    db.execute(_BUMP)
    time.sleep(PAUSE_SECONDS)
    return {"ok": True}


@app.post("/two_def")
def two_def(db=Depends(deps.get_db)) -> dict[str, bool]:
    """A form handler written the right way: blocking work in a worker thread."""
    db.execute(text("SET LOCAL lock_timeout = '8s'"))
    db.execute(_BUMP)
    return {"ok": True}


@app.post("/two_async")
async def two_async(db=Depends(deps.get_db)) -> dict[str, bool]:
    """The deliberately bad variant: blocking database work on the event loop."""
    db.execute(text("SET LOCAL lock_timeout = '6s'"))
    db.execute(_BUMP)
    return {"ok": True}


@app.post("/one_async")
async def one_async(db=Depends(deps.get_db)) -> dict[str, bool]:
    """Take the row lock without using a worker thread, then wait on the loop."""
    import asyncio

    db.execute(_BUMP)
    await asyncio.sleep(PAUSE_SECONDS)
    return {"ok": True}
