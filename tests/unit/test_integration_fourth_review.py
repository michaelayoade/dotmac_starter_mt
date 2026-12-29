"""Fourth review: no reader from the application, and four gaps beside it."""

from __future__ import annotations

import base64
import inspect
import uuid

import pytest
from dotmac_integration import dispatch, ingress, polling, provisioning, query_contract
from dotmac_integration.provisioning import request_provision_cancel
from dotmac_integration.secret_refs import SecretValueError, validate_config_revision

from tests.unit import test_integration_step_secrets as steps

_setup = steps._setup
db = steps.db

CALLS = (
    dispatch.invoke,
    polling.invoke_poll,
    polling.poll_once,
    ingress.verify_and_normalize,
    ingress.challenge_response,
    ingress.receive,
    ingress.answer_challenge,
    provisioning.invoke_provision,
    query_contract.execute_prepared_query,
)


@pytest.mark.parametrize("call", CALLS, ids=lambda call: call.__name__)
def test_no_call_takes_a_reader_from_the_application(call) -> None:
    assert "resolve_secrets" not in inspect.signature(call).parameters


@pytest.mark.parametrize("name", ["psk", "pin", "community", "snmp-community"])
def test_connection_settings_refuse_a_short_secret_name(name: str) -> None:
    for value in ("invented-value", 48151623):
        with pytest.raises(SecretValueError, match=name):
            validate_config_revision({name: value}, {})


def test_a_word_that_only_contains_one_is_still_a_setting() -> None:
    validate_config_revision({"ping_seconds": 5, "community_id": "one"}, {})


@pytest.mark.parametrize("before", ["", "/", "-", "path/", "id-", "a/bc-"])
def test_base64_is_found_after_a_separator_and_across_lines(before: str) -> None:
    from dotmac_integration.sealed_inputs import _holds

    value = "generated-" + uuid.uuid4().hex
    written = base64.b64encode(value.encode()).decode()
    assert _holds(before + written, [value])
    assert _holds(before + written[:11] + "\n" + written[11:], [value])


def test_a_reason_typed_during_the_last_step_is_withheld(db) -> None:
    value = "generated-" + uuid.uuid4().hex

    class Late(steps._Seen):
        def apply(self, request):
            request_provision_cancel(db, operation, reason=f"wrong {value}")
            db.flush()
            return super().apply(request)

    registry, _, binding = steps._enabled(db, Late())
    operation, _ = steps._submit(db, registry, binding, [steps.ROUTEROS], {"wg": value})
    steps._drive(db, registry, operation, rounds=2)
    db.refresh(operation)
    assert operation.state == "succeeded"
    assert operation.cancel_reason == "withheld: it held a secret"
    assert (value in steps._dump(db)) is False
