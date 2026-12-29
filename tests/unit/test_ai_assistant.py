"""The assistant: off to start with, nothing sensitive leaves, one send per turn.
Made-up data throughout."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from dotmac_ai_operations import assistant, assistant_settings, tools
from dotmac_connector_model.plugin import KEY, MODEL, PLUGIN, ModelConnector
from dotmac_integration.spi import QueryRequest, QueryStatus
from dotmac_kernel.datasets import Use

CONFIG = {
    "address": "https://models.example.test/v1",
    "model": "made-up-model",
    "monthly_usage_limit": 1000,
}


def _ask(handler, payload, config=CONFIG):
    connector = ModelConnector(transport=httpx.MockTransport(handler))
    return connector.request_handler_for(MODEL).query(
        QueryRequest(
            installation_id=uuid4(),
            capability_id=MODEL,
            payload=payload,
            config=config,
            secrets={KEY: "made-up"},
        )
    )


def _turn(**more):
    return {"messages": [{"role": "user", "content": "hello"}], "tools": [], **more}


def test_it_starts_off_with_nothing_released() -> None:
    assert assistant_settings.ENABLED.default is False
    assert assistant_settings.RELEASED.default == ""
    assert assistant_settings.CONNECTION.default == ""
    assert tools.sharable("", "made-up") == ()
    assert tools.released("a.b@made-up, c.d@other", "made-up") == {"a.b"}
    assert tools.released("a.b", "made-up") == frozenset()


def test_sensitive_private_and_unheld_fields_never_leave() -> None:
    def column(name, **more):
        return SimpleNamespace(
            name=name,
            private=more.get("private", False),
            whole=False,
            permission=more.get("permission"),
            free_text=more.get("free_text", False),
        )

    names = ["title", "bank_account_number", "salary", "nin", "api_token"]
    data = SimpleNamespace(
        columns=[column(n) for n in names]
        + [column("note", private=True), column("cost", permission="made.up")]
        + [column("details", free_text=True)],
        allows=lambda name, road: True,
    )
    assert tools.fields(data, lambda code: False, Use.PAGE) == ("title",)
    released = tools.fields(data, lambda code: False, Use.PAGE, free=True)
    assert released == ("title", "details")


def test_one_turn_is_sent_once_and_a_failure_is_not_retried() -> None:
    sent = []

    def broken(request):
        sent.append(request)
        raise httpx.ReadTimeout("slow", request=request)

    result = _ask(broken, _turn())
    assert result.status is QueryStatus.SUCCEEDED
    assert result.observation == {"problem": "timed_out"}
    assert len(sent) == 1


@pytest.mark.parametrize(
    ("config", "payload", "problem"),
    [
        (
            {**CONFIG, "address": "http://models.example.test/v1"},
            _turn(),
            "address_not_secure",
        ),
        (
            {**CONFIG, "address": "http://localhost/v1", "model": "x-cloud"},
            _turn(),
            "model_leaves_the_server",
        ),
        (CONFIG, _turn(used_tokens_this_month=1000), "monthly_token_limit"),
    ],
)
def test_nothing_is_sent_when_refused(config, payload, problem) -> None:
    result = _ask(lambda request: pytest.fail("sent"), payload, config)
    assert result.observation == {"problem": problem}


def test_the_connection_test_only_lists_models() -> None:
    seen = []

    def models(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"data": []})

    assert _ask(models, PLUGIN.test_question[1]).status is QueryStatus.SUCCEEDED
    assert seen == [("GET", "/v1/models")]


def test_a_summary_never_follows_a_tool_call() -> None:
    row = SimpleNamespace(
        use=assistant.SUMMARY,
        rounds=0,
        input_tokens=0,
        output_tokens=0,
        sent=[],
    )
    call = {"id": "1", "name": "search", "arguments": {}}
    assistant.record(row, {"text": "done", "calls": [call]})
    assert row.status == assistant.ANSWERED
    assert row.answer == "done"
