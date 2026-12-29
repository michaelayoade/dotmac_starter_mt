"""The account and identity lookups, against made-up answers only."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from dotmac_connector_mono.identity import IDENTITY_CHECK, MonoIdentityConnector
from dotmac_connector_paystack.lookup import (
    ACCOUNT_CHECK,
    BANK_LIST,
    PaystackLookupConnector,
)
from dotmac_integration.spi import QueryRequest, QueryStatus


def _transport(status, body):
    return httpx.MockTransport(lambda _: httpx.Response(status, json=body))


def _query(plugin, capability_id, payload):
    return plugin.request_handler_for(capability_id).query(
        QueryRequest(
            installation_id=uuid.uuid4(),
            capability_id=capability_id,
            payload=payload,
            config={},
            secrets={"api_secret_key": "made-up-key"},
        )
    )


_ACCOUNT = {"number": "0000000001", "bank_code": "000"}


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (
            200,
            {"status": True, "data": {"account_name": "ADA OBI"}},
            QueryStatus.SUCCEEDED,
        ),
        (
            422,
            {"status": False, "message": "Could not resolve account name. Check."},
            QueryStatus.NOT_FOUND,
        ),
        (
            422,
            {"status": False, "message": "Unknown bank code"},
            QueryStatus.PROVIDER_UNAVAILABLE,
        ),
        (
            401,
            {"status": False, "message": "Invalid key"},
            QueryStatus.UNAUTHORIZED_PROVIDER_SESSION,
        ),
    ],
)
def test_only_the_exact_refusal_means_the_account_is_unknown(status, body, expected):
    plugin = PaystackLookupConnector(transport=_transport(status, body))
    assert _query(plugin, ACCOUNT_CHECK, _ACCOUNT).status is expected


def test_the_bank_list_is_codes_and_names():
    body = {"status": True, "data": [{"code": "000", "name": "Made Up", "id": 1}]}
    plugin = PaystackLookupConnector(transport=_transport(200, body))
    answer = _query(plugin, BANK_LIST, {})
    assert [dict(bank) for bank in answer.observation["banks"]] == [
        {"code": "000", "name": "Made Up"}
    ]


def test_identity_says_fits_or_not_and_returns_nothing_else():
    body = {"data": {"firstname": "ADA", "surname": "OBI", "birthdate": "01-02-1990"}}
    plugin = MonoIdentityConnector(transport=_transport(200, body))
    answer = _query(
        plugin,
        IDENTITY_CHECK,
        {
            "number": "00000000000",
            "first_name": "Ada",
            "last_name": "Eze",
            "date_of_birth": "1990-02-01",
        },
    )
    assert answer.status is QueryStatus.SUCCEEDED
    assert dict(answer.observation["matches"]) == {
        "first_name": True,
        "last_name": False,
        "date_of_birth": True,
    }
    assert "OBI" not in json.dumps(dict(answer.observation["matches"]))


def test_an_identity_answer_without_the_asked_field_is_refused():
    plugin = MonoIdentityConnector(transport=_transport(200, {"data": {}}))
    answer = _query(
        plugin, IDENTITY_CHECK, {"number": "00000000000", "first_name": "Ada"}
    )
    assert answer.status is QueryStatus.MALFORMED_PROVIDER_RESPONSE


def test_a_capability_is_set_up_only_when_its_settings_are_entered():
    from dotmac_connector_paystack import MANIFEST
    from dotmac_integration.connections import fields_of, usable
    from dotmac_integration.lifecycle import _schema_error_codes

    required = {item.name for item in fields_of(MANIFEST) if item.required}
    assert required == set()
    observing = set(usable(MANIFEST, {}))
    refunding = set(usable(MANIFEST, {"timeout_seconds": 10}))
    assert observing < refunding
    assert not _schema_error_codes(MANIFEST, refunding, {"timeout_seconds": 10})
    assert not _schema_error_codes(MANIFEST, observing, {})
    assert _schema_error_codes(MANIFEST, refunding, {"timeout_seconds": 10, "x": 1})
