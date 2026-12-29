"""Calls to providers are counted by provider and result; a relay counts wherever
it runs."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.messaging import worker
from dotmac_kernel.monitoring import MonitoringSettings, events, setup_monitoring
from dotmac_kernel.monitoring.metrics import render
from dotmac_kernel.monitoring.outbound import outbound_call, record_outbound_call
from dotmac_kernel.testing.stand_ins import stand_in


def _settings() -> MonitoringSettings:
    return MonitoringSettings(
        service_name="svc", required_checks="", metrics_enabled=True
    )


def _value(sample: str) -> float:
    for line in render()[0].decode().splitlines():
        name, _, value = line.rpartition(" ")
        if name == sample:
            return float(value)
    return 0.0


def _calls(provider: str, status: str) -> float:
    return _value(
        f'integration_requests_total{{provider="{provider}",status="{status}"}}'
    )


def test_a_call_is_counted_by_provider_and_result():
    setup_monitoring(None, _settings(), component="worker")
    before = _calls("paystack", "succeeded"), _calls("paystack", "raised")

    with outbound_call("paystack"):
        pass
    with pytest.raises(OSError), outbound_call("paystack"):
        raise OSError("refused")

    assert _calls("paystack", "succeeded") == before[0] + 1
    assert _calls("paystack", "raised") == before[1] + 1


@pytest.mark.parametrize(
    "address", ["pay.example.com", "192.0.2.7", "https://x.example/y?token=abc"]
)
def test_an_address_never_becomes_a_label(address):
    setup_monitoring(None, _settings(), component="web")

    record_outbound_call(address, "succeeded", 0.1)

    assert address not in render()[0].decode()


def test_a_relay_pass_inside_a_job_is_counted(monkeypatch):
    setup_monitoring(None, _settings(), component="worker")
    monkeypatch.setattr(
        worker, "claim_batch", stand_in(worker.claim_batch, lambda db, **_: [])
    )
    arguments = {
        "dispatcher_db": SimpleNamespace(commit=lambda: None),
        "tenant_session_factory": lambda: None,
        "transport": worker.LoggingTransport(),
        "worker_id": "w",
    }

    worker.run_once(**arguments)

    assert _value("outbox_relay_last_poll_timestamp_seconds") > 0
    before = _value("outbox_relay_cycle_errors_total")

    def fail(db, **_):
        raise OSError("down")

    monkeypatch.setattr(worker, "claim_batch", fail)
    with pytest.raises(OSError), events.relay_pass():
        worker.run_once(**arguments)

    assert _value("outbox_relay_cycle_errors_total") == before + 1
