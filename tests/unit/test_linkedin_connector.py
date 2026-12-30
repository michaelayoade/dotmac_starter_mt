from __future__ import annotations

import hashlib
import hmac
import json

from dotmac_connector_linkedin import MANIFEST, __version__, reads
from dotmac_connector_linkedin.plugin import (
    CLIENT_SECRET,
    LEAD_CAPABILITY,
    SIGNATURE_HEADER,
    SOCIAL_CAPABILITY,
    LinkedInPlugin,
)
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.reads import ReadRefused
from dotmac_integration.spi import ConnectorMode, IngressRequest

FORM = "3162"


def _signature(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), b"hmacsha256=" + body, hashlib.sha256).hexdigest()


def test_manifest_hears_notices_and_reads_only_linkedin() -> None:
    plugin = LinkedInPlugin()
    assert MANIFEST.connector_key == "linkedin"
    assert MANIFEST.version == __version__ == "0.1.0a2"
    assert MANIFEST.capability_ids == {
        SOCIAL_CAPABILITY,
        LEAD_CAPABILITY,
        "leads.receive.v1",
        "adverts.read.v1",
    }
    assert plugin.modes == frozenset({ConnectorMode.INGRESS, ConnectorMode.POLL})
    assert tuple(item.name for item in MANIFEST.secret_bindings or ()) == (
        CLIENT_SECRET,
        "access_token",
    )
    assert MANIFEST.egress is not None
    assert MANIFEST.egress.hosts == ("api.linkedin.com",)
    assert [item.version for item in plugin.historical_manifests] == ["0.1.0a1"]
    assert_plugin_conforms(plugin)


def test_challenge_echoes_the_code_and_documented_hmac_as_json() -> None:
    handler = LinkedInPlugin().ingress_handler_for(SOCIAL_CAPABILITY)
    request = IngressRequest(params={"challengeCode": "abc-123"})
    acknowledgement = handler.challenge(
        request,
        config={},
        secrets={CLIENT_SECRET: "held-client-secret"},
    )
    assert acknowledgement is not None
    assert acknowledgement.media_type == "application/json"
    assert json.loads(acknowledgement.body) == {
        "challengeCode": "abc-123",
        "challengeResponse": hmac.new(
            b"held-client-secret", b"abc-123", hashlib.sha256
        ).hexdigest(),
    }


def test_post_verification_uses_exact_raw_bytes_and_x_li_signature() -> None:
    raw = b'{"notificationId":"n-1","action":"LIKE"}'
    handler = LinkedInPlugin().ingress_handler_for(SOCIAL_CAPABILITY)
    accepted = handler.verify(
        IngressRequest(
            raw_body=raw,
            headers={SIGNATURE_HEADER: _signature(raw, "held-client-secret")},
        ),
        config={},
        secrets={CLIENT_SECRET: "held-client-secret"},
    )
    changed = handler.verify(
        IngressRequest(
            raw_body=raw + b" ",
            headers={SIGNATURE_HEADER: _signature(raw, "held-client-secret")},
        ),
        config={},
        secrets={CLIENT_SECRET: "held-client-secret"},
    )
    prefixed_header = handler.verify(
        IngressRequest(
            raw_body=raw,
            headers={
                SIGNATURE_HEADER: f"hmacsha256={_signature(raw, 'held-client-secret')}"
            },
        ),
        config={},
        secrets={CLIENT_SECRET: "held-client-secret"},
    )
    assert accepted is True
    assert changed is False
    assert prefixed_header is False


def test_social_action_is_a_provider_fact_not_a_product_decision() -> None:
    raw = json.dumps(
        {
            "type": "ORGANIZATION_SOCIAL_ACTION_NOTIFICATIONS",
            "notifications": [
                {
                    "notificationId": "n-1",
                    "action": "COMMENT",
                    "organizationalEntity": "urn:li:organization:123",
                    "sourcePost": "urn:li:share:456",
                    "generatedActivity": "urn:li:comment:789",
                    "lastModifiedAt": 1787212200000,
                }
            ],
        }
    ).encode()
    handler = LinkedInPlugin().ingress_handler_for(SOCIAL_CAPABILITY)
    events, acknowledgement = handler.normalize(IngressRequest(raw_body=raw), config={})
    assert acknowledgement is not None and acknowledgement.body == b""
    assert len(events) == 1
    assert events[0].provider_event_id == "n-1"
    assert events[0].event_type == SOCIAL_CAPABILITY
    assert events[0].payload["provider_action"] == "COMMENT"
    assert events[0].payload["provider_organization"] == "urn:li:organization:123"
    assert "ticket" not in events[0].payload
    assert "lead_status" not in events[0].payload


def test_lead_sync_uses_response_urn_plus_occurrence_for_identity() -> None:
    handler = LinkedInPlugin().ingress_handler_for(LEAD_CAPABILITY)
    first = {
        "type": "LEAD_ACTION",
        "leadAction": "CREATED",
        "leadGenFormResponse": "urn:li:leadGenFormResponse:1",
        "occurredAt": 1787212200000,
    }
    second = {**first, "leadAction": "DELETED", "occurredAt": 1787212300000}
    first_events, _ = handler.normalize(
        IngressRequest(raw_body=json.dumps(first).encode()), config={}
    )
    second_events, _ = handler.normalize(
        IngressRequest(raw_body=json.dumps(second).encode()), config={}
    )
    assert first_events[0].provider_event_id == (
        "urn:li:leadGenFormResponse:1:1787212200000"
    )
    assert second_events[0].provider_event_id == (
        "urn:li:leadGenFormResponse:1:1787212300000"
    )
    assert first_events[0].payload["provider_action"] == "CREATED"
    assert second_events[0].payload["provider_action"] == "DELETED"


def test_a_lead_carries_the_words_the_person_agreed_to() -> None:
    from dotmac_connector_linkedin.reads import lead_of

    form = {
        "name": "Ask",
        "content": {
            "questions": [
                {"questionId": 1, "name": "email", "predefinedField": "EMAIL"}
            ],
            "legalInfo": {
                "consents": [{"id": 4, "consent": {"localized": {"en_US": "Mail me"}}}]
            },
        },
    }
    item = {
        "id": "made-up",
        "versionedLeadGenFormUrn": (
            "urn:li:versionedLeadGenForm:(urn:li:leadGenForm:3162,1)"
        ),
        "submittedAt": 1_686_182_358_881,
        "leadMetadata": {
            "sponsoredLeadMetadata": {"campaign": "urn:li:sponsoredCampaign:7"}
        },
        "formResponse": {
            "answers": [
                {
                    "questionId": 1,
                    "answerDetails": {
                        "textQuestionAnswer": {"answer": "ada@example.com"}
                    },
                }
            ],
            "consentResponses": [{"consentId": 4, "accepted": True}],
        },
    }
    lead = lead_of(item, form)
    assert lead["form_id"] == "3162" and lead["campaign_id"] == "7"
    assert lead["person"]["email"] == "ada@example.com"  # type: ignore[index]
    assert lead["consents"][0]["text"] == "Mail me"  # type: ignore[index]


def test_an_older_stretch_refused_twice_does_not_grow(monkeypatch) -> None:
    asked: list[tuple[int, int]] = []

    def responses(self, client, held, since, until, forms, unread, aside, only=""):
        if only:
            asked.append((since, until))
            raise ReadRefused("made_up")
        forms[FORM] = {}
        return []

    monkeypatch.setattr(reads.LinkedInReads, "_responses", responses)
    cursor = json.dumps({"since": 5000, "forms": {FORM: 1000}})
    for _ in range(2):
        cursor = reads.LinkedInReads()._leads(None, None, cursor, {}).next_cursor
    assert asked == [(1000, 5000), (1000, 5000)]
    assert json.loads(cursor)["forms"] == {FORM: [1000, 5000]}
