"""Optional and required assets, and the register's rules without a database."""

from __future__ import annotations

import time
from datetime import datetime
from uuid import uuid4

import pytest
from dotmac_document_rendering import (
    IssueError,
    IssueRequest,
    PdfRefused,
    issue_document,
    register,
)
from dotmac_document_rendering.assets import (
    AssetLoader,
    AssetPolicy,
    OmittedAsset,
    _Skipped,
)
from dotmac_kernel.cache import TenantScope


def _loader(**policy) -> AssetLoader:
    return AssetLoader(
        AssetPolicy(**policy),
        files=None,
        deadline=time.monotonic() + 30,
    )


def test_an_asset_is_required_unless_marked_optional() -> None:
    required = _loader()
    with pytest.raises(PdfRefused):
        required.load("file:///etc/hosts")
    assert [r.code for r in required.refusals] == ["source_not_allowed"]
    assert required.omitted == {}

    optional = _loader()
    with pytest.raises(_Skipped) as skipped:
        optional.load("optional:https://assets.example.com/a.png?token=x")
    assert not isinstance(skipped.value, PdfRefused)
    assert optional.refusals == []
    assert list(optional.omitted.values()) == [
        OmittedAsset("https://assets.example.com/a.png", "source_not_allowed")
    ]


def test_an_omitted_data_asset_records_no_bytes() -> None:
    loader = _loader(max_asset_bytes=1)
    with pytest.raises(_Skipped, match="asset_too_large"):
        loader.load("optional:data:text/plain,secret")
    assert list(loader.omitted) == ["data:"]


def test_the_time_limit_is_never_optional() -> None:
    expired = AssetLoader(AssetPolicy(), files=None, deadline=time.monotonic() - 1)
    with pytest.raises(PdfRefused):
        expired.load("optional:data:text/plain,a")
    assert expired.omitted == {}


def test_a_loaded_but_unusable_asset_is_recorded_either_way() -> None:
    loader = _loader()
    loader.unusable("data:image/png,broken")
    loader.unusable("optional:data:image/png,broken")
    assert [r.code for r in loader.refusals] == ["asset_unusable"]
    assert [o.reason for o in loader.omitted.values()] == ["asset_unusable"]


@pytest.mark.parametrize(
    "change",
    [
        {"request_key": ""},
        {"record_type": "Invoice"},
        {"issued_at": datetime(2026, 12, 22)},
    ],
)
def test_a_malformed_request_is_refused_before_anything_runs(change) -> None:
    values = {
        "request_key": "k",
        "record_type": "a.b",
        "record_id": uuid4(),
        "template_code": "t",
        "template_version": "1",
        "issued_by": uuid4(),
        "issued_at": datetime.fromisoformat("2026-12-22T10:00:00+00:00"),
        "filename": "a.pdf",
    }
    values.update(change)

    with pytest.raises(IssueError) as refused:
        issue_document(
            None,  # type: ignore[arg-type]
            scope=TenantScope(uuid4()),
            request=IssueRequest(**values),
            render=lambda number: pytest.fail("rendered"),
            files=None,  # type: ignore[arg-type]
        )
    assert refused.value.code == "request_invalid"


def test_a_message_carries_the_issued_bytes_and_never_renders() -> None:
    asked = []

    class Context:
        db = None
        tenant_id = uuid4()

        class ref:  # noqa: N801
            ref = str(uuid4())

    def reprint(db, *, scope, document_id, files):
        asked.append((scope.tenant_id, str(document_id)))
        return b"%PDF issued"

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(register, "reprint_document", reprint)
        assert register.issued_attachment(None)(Context()) == b"%PDF issued"
    assert asked == [(Context.tenant_id, Context.ref.ref)]
