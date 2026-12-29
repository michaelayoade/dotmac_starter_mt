"""The reporter of one process. It catches uncaught exceptions and sends only
what ``before_send`` (the kernel's scrubbing) returns."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import sentry_sdk
from dotmac_integration.typed_connection import pinned_pool
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import HttpTransport


def dsn(address: str, key: str) -> str:
    parts = urlsplit(address)
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
        raise ValueError("address")
    return urlunsplit((parts.scheme, f"{key}@{parts.netloc}", parts.path, "", ""))


class _Checked(HttpTransport):
    """The SDK's transport, held to the typed address like every other call."""

    def _make_pool(self, *given: Any, **named: Any) -> Any:
        return pinned_pool(super()._make_pool(*given, **named))


class Sender:
    def start(
        self,
        *,
        address: str,
        key: str,
        before_send: Callable[[Any, Any], Any],
        release: str,
        environment: str,
        server_name: str,
    ) -> None:
        sentry_sdk.init(
            dsn=dsn(address, key),
            transport=_Checked,
            # Behind a proxy the address cannot be checked.
            http_proxy="",
            https_proxy="",
            release=release,
            environment=environment,
            server_name=server_name,
            include_local_variables=False,
            send_default_pii=False,
            max_request_body_size="never",
            max_breadcrumbs=0,
            traces_sample_rate=0.0,
            # No release or environment headers on calls to providers.
            trace_propagation_targets=[],
            auto_session_tracking=False,
            shutdown_timeout=2,
            # Log lines are not reports: only exceptions are.
            integrations=[LoggingIntegration(level=None, event_level=None)],
            before_send=before_send,
            before_send_transaction=lambda event, hint: None,
            before_breadcrumb=lambda crumb, hint: None,
        )

    def stop(self) -> None:
        sentry_sdk.get_client().close(timeout=0)
        sentry_sdk.get_global_scope().set_client(None)


SENDER = Sender()
