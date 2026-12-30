"""Approval of a mailing and of a post is a setting, off at the start."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_approvals import SUBMITTER, StepKind
from dotmac_campaigns import approval as mailing_words
from dotmac_campaigns import approval_link as mailing
from dotmac_campaigns.settings import MAILING_APPROVAL
from dotmac_content import approval as post_words
from dotmac_content import approval_link as post
from dotmac_content.settings import POST_APPROVAL
from dotmac_kernel.testing.stand_ins import stand_in


def test_approval_is_off_at_the_start() -> None:
    assert MAILING_APPROVAL.default is False
    assert POST_APPROVAL.default is False


def test_one_person_is_enough_unless_the_process_asks_more() -> None:
    for owner in (mailing, post):
        assert owner.PROCESS.own_people == (SUBMITTER,)
        (step,) = owner.PROCESS.default_definition.otherwise
        assert step.kind == StepKind.APPROVAL
        assert owner.PROCESS.default_settings.allow_own_approval is True
        assert owner.REGISTERED.code == owner.PROCESS.code


def test_each_module_composes_approvals_only_as_a_link() -> None:
    from dotmac_campaigns.manifest import module as campaigns
    from dotmac_content.manifest import module as content

    for owner, link in ((campaigns, mailing.module), (content, post.module)):
        assert "approvals" not in owner.works_with
        (found,) = (one for one in owner.links if "approvals" in one.joins)
        assert found.joins == link.joins == (owner.code, "approvals")


@pytest.mark.parametrize("words", [mailing_words, post_words])
def test_with_the_setting_on_and_no_approvals_nothing_goes_out(
    monkeypatch: pytest.MonkeyPatch, words: Any
) -> None:
    monkeypatch.setattr(words, "_road", lambda: None)
    row = SimpleNamespace(tenant_id=uuid4())
    monkeypatch.setattr(words, "approval_on", lambda *a: True)
    assert words.clear(None, row, None) == words.NOT_HERE
    monkeypatch.setattr(words, "approval_on", lambda *a: False)
    assert words.clear(None, row, None) is None


def test_a_mailing_is_asked_about_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # reads the real columns: a wrong name breaks here
    seen: list[str] = []
    read = SimpleNamespace(
        scalar=lambda q: seen.append(str(q)) or uuid4(),
        scalars=lambda q: seen.append(str(q)) or [],
        flush=lambda: None,
    )
    row: Any = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        name="Made up",
        approval_run_id=None,
        repeat_every=None,
        repeat_until=None,
        date_code=None,
    )
    monkeypatch.setattr(mailing, "_row", stand_in(mailing._row, lambda *a: row))
    monkeypatch.setattr(mailing, "KernelPeople", lambda *a: None)
    monkeypatch.setattr(
        mailing,
        "start_run",
        stand_in(mailing.start_run, lambda *a, **k: SimpleNamespace(id=9)),
    )
    ctx: Any = SimpleNamespace(
        db=read, tenant_id=row.tenant_id, actor=SimpleNamespace(id=uuid4())
    )
    mailing._ask(ctx, row.id, {})
    assert row.approval_run_id == 9
    assert any("revision_number" in query for query in seen)


def test_the_approval_switches_ask_a_right_of_their_own() -> None:
    from dotmac_campaigns.manifest import module as campaigns
    from dotmac_content.manifest import module as content

    for owner, key, writes in (
        (campaigns, "mailing_needs_approval", "campaigns.campaign.change"),
        (content, "post_needs_approval", "content.post.change"),
    ):
        (switch,) = (
            field
            for page in owner.settings_pages
            for field in page.fields
            if field.key == key
        )
        assert switch.manage == f"{owner.code}.approval.configure" != writes
        (right,) = (p for p in owner.permissions if p.code == switch.manage)
        assert tuple(right.default_roles) == ("admin",)


@pytest.mark.parametrize(("now", "stands"), [("3/", True), ("4/", False)])
def test_words_changed_after_the_yes_ask_again(
    monkeypatch: pytest.MonkeyPatch, now: str, stands: bool
) -> None:
    step = SimpleNamespace(approved_words="3/")
    read: Any = SimpleNamespace(scalar=lambda q: uuid4(), scalars=lambda q: [step])
    monkeypatch.setattr(
        mailing_words,
        "approval_on",
        stand_in(mailing_words.approval_on, lambda *a: True),
    )
    monkeypatch.setattr(
        mailing_words, "words", stand_in(mailing_words.words, lambda *a: now)
    )
    row = SimpleNamespace(id=uuid4(), tenant_id=uuid4())
    assert mailing_words.words_stand(read, row) is stands


def test_a_yes_to_a_repeat_is_kept_for_the_later_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first: Any = SimpleNamespace(id=uuid4())
    row: Any = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), approval_run_id=uuid4(), repeated_from=first.id
    )
    steps = {
        row.id: [SimpleNamespace(position=1, approved_words=None)],
        first.id: [SimpleNamespace(position=1, approved_words="3/")],
    }
    monkeypatch.setattr(mailing, "_steps", lambda db, c: steps[c.id])
    monkeypatch.setattr(
        mailing, "_digest", stand_in(mailing._digest, lambda *a: "sha256:x")
    )
    monkeypatch.setattr(mailing, "words", stand_in(mailing.words, lambda *a: "4/"))
    monkeypatch.setattr(
        mailing,
        "take_clearance",
        stand_in(mailing.take_clearance, lambda *a, **k: None),
    )
    db: Any = SimpleNamespace(get=lambda *a: first, flush=lambda: None)
    assert mailing._clear(db, row, None) is None
    assert steps[row.id][0].approved_words == "4/"
    assert steps[first.id][0].approved_words == "4/"
