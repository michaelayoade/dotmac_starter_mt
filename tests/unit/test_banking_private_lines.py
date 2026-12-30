"""Private payments: one total for readers; names ask the source's own right."""

from __future__ import annotations

from dotmac_banking import private_lines
from dotmac_banking.manifest import module
from dotmac_banking.paying import PaymentSource


def test_a_source_is_not_private_unless_it_says_so() -> None:
    source = PaymentSource(
        source_kind="test.item",
        right="test.pay",
        waiting=lambda *_: (),
        read=lambda *_: None,
        paid=lambda *_: None,
    )
    assert source.private_lines == ""


def test_no_list_shows_the_lines_of_a_private_source(monkeypatch) -> None:
    monkeypatch.setattr(
        private_lines, "private_rights", lambda: {"test.salary": "test.see"}
    )
    for condition in (
        private_lines.line_filter(None),
        private_lines.statement_filter(None),
    ):
        said = str(condition.compile(compile_kwargs={"literal_binds": True}))
        assert "test.salary" in said
        assert "NOT" in said


def test_nobody_holds_the_right_that_would_list_them_all() -> None:
    (spec,) = (p for p in module.permissions if p.code == private_lines.NO_LIST)
    assert spec.default_roles == (spec.code,) and spec.sensitive


def test_a_private_account_has_its_own_right() -> None:
    from dotmac_banking.manifest import module

    right = next(p for p in module.permissions if p.code == "banking.account.privacy")
    assert "make_private" in " ".join(module.commands)
    assert right.default_roles == ("banking.account.privacy",)
