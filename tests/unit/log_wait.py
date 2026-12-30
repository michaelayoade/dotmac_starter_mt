"""Wait for the background log writer before reading what it wrote.

A log call waits only a moment for its line, so on a busy machine a test that
reads the output at once can find it not there yet. ``writer.drain`` does not
help then: it stops waiting once the writer has been called stalled.
"""

from __future__ import annotations

from dotmac_kernel.monitoring import writer


def written(seconds: float = 30.0) -> None:
    """Return when every line handed to the writer so far has been written."""
    current = writer._writer
    with current.condition:
        assert current.condition.wait_for(
            lambda: current.done >= current.sent, seconds
        ), "the log writer did not finish"
