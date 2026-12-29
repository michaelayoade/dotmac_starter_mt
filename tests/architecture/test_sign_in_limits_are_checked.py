"""The reference assembly refuses to start in production with no sign-in limit."""

from __future__ import annotations

import asyncio
import dataclasses
import ipaddress

import pytest
from dotmac_kernel import app_factory, create_app
from dotmac_kernel.assembly import RequestEvidenceConfigurationV1
from dotmac_kernel.config import settings
from dotmac_kernel.request_evidence import TrustedProxyPolicy

from app.assembly import assembly


def _start(app) -> None:
    async def run() -> None:
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(run())


def test_the_reference_assembly_refuses_an_unlimited_sign_in(monkeypatch) -> None:
    """The application is started, not only asked: the refusal is the kernel's
    on what the sign-in check returns."""
    monkeypatch.setattr(settings, "anonymous_rate_limit_routes", "")
    monkeypatch.setattr(settings, "environment", "production")
    # The rest of a production configuration is not under test here.
    monkeypatch.setattr(app_factory, "validate_settings", lambda _settings: [])
    proxied = dataclasses.replace(
        assembly,
        request_evidence=RequestEvidenceConfigurationV1(
            trusted_proxies=TrustedProxyPolicy(
                networks=(ipaddress.ip_network("192.0.2.0/24"),)
            )
        ),
    )
    with pytest.raises(RuntimeError, match="POST /admin/login"):
        _start(create_app(proxied))
