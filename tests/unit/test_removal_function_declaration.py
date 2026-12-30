"""The published removal function: what an app may rely on before accepting it."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest
from dotmac_kernel import migrations
from dotmac_kernel.migrations import verify

_MIGRATION = (
    Path(migrations.__file__).parent / "versions/20261222_0043_record_removal.py"
)


def _body() -> str:
    source = _MIGRATION.read_text()
    after = source.split("LANGUAGE plpgsql SECURITY DEFINER", 1)[1]
    return after.split("AS $fn$", 1)[1].split("$fn$", 1)[0]


class _Bind:
    """Answers the verifier's one catalogue query."""

    class dialect:
        name = "postgresql"

    def __init__(self, body: str) -> None:
        self.row = (
            True,
            ["search_path=pg_catalog, pg_temp"],
            "app_admin",
            True,
            False,
            False,
            body,
        )

    def execute(self, *_args: object) -> _Bind:
        return self

    def one_or_none(self) -> tuple[object, ...]:
        return self.row


class _Refused(Exception):
    pass


@pytest.fixture(autouse=True)
def _plain_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    # The real one names the app's provider binding, which no unit test has.
    def fail(_name: str, message: str) -> None:
        raise _Refused(message)

    monkeypatch.setattr(verify, "_fail", fail)


def test_the_published_digest_is_the_migrations_body() -> None:
    declared = verify.REMOVE_BINNED_RECORD
    assert declared in verify.DECLARED_REMOVAL_FUNCTIONS
    assert sha256(_body().encode()).hexdigest() == declared.body_sha256


def test_the_original_body_passes() -> None:
    verify.verify_record_removal(_Bind(_body()))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "change",
    [
        lambda body: body.replace("IS DISTINCT FROM", "IS NOT DISTINCT FROM"),
        lambda body: body + "\n",
        lambda body: "BEGIN DELETE FROM public.audit_events; END",
    ],
)
def test_a_changed_body_is_refused(change) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(_Refused, match="not the published one"):
        verify.verify_record_removal(_Bind(change(_body())))  # type: ignore[arg-type]
