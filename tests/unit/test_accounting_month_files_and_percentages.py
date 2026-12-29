"""Who opens the files on a month, and what a percentage line must say.

Made-up data. Written, not run (no tests until phase 13).
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import files, forms
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in


class _Db:
    def scalar(self, statement):
        return uuid4()


@pytest.mark.parametrize(
    ("held", "may"),
    [
        ({"accounting.fiscal_year.read", "accounting.report.read"}, True),
        ({"accounting.fiscal_year.read"}, False),
        ({"accounting.report.read"}, False),
        (set(), False),
    ],
)
def test_a_month_file_needs_the_months_and_the_reports_right(held, may):
    found = files._may_see(
        _Db(),
        scope=SimpleNamespace(tenant_id=uuid4()),
        person_id=uuid4(),
        holds=held.__contains__,
        record_id=uuid4(),
    )
    assert found is may


@pytest.mark.parametrize(
    "values",
    [
        {"ratio_of": 1},
        {"ratio_over": 2},
        {"ratio_of": 1, "ratio_over": 2, "from_code": "4000"},
        {"ratio_of": 1, "ratio_over": 2, "to_code": "4999"},
    ],
)
def test_half_a_percentage_or_one_with_accounts_is_refused(values):
    with pytest.raises(ConflictError):
        forms._whole_percentage(values)


def test_a_whole_percentage_and_a_plain_line_pass():
    forms._whole_percentage({"ratio_of": 1, "ratio_over": 2})
    forms._whole_percentage({"from_code": "4000"})


@pytest.mark.parametrize("field", ["id", "tenant_id", "status", "created_at"])
@pytest.mark.parametrize("save", [forms.create_statement_line, forms.change_statement_line])
def test_layout_line_rejects_non_form_fields_before_accessing_the_session(save, field):
    with pytest.raises(ConflictError):
        save(SimpleNamespace(), uuid4(), {"label": "Changed", field: "wrong"})


def test_layout_line_edit_preserves_omissions_and_accepts_false_and_blank(monkeypatch):
    line = SimpleNamespace(label="Kept", position=4, from_code="111", to_code="112",
                           ratio_of=None, ratio_over=None, is_active=True)
    monkeypatch.setattr(forms, "_mine", stand_in(forms._mine, lambda *_: line))
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None))
    forms.change_statement_line(ctx, uuid4(), {"from_code": None, "is_active": False})
    assert (line.from_code, line.to_code, line.is_active) == ("", "112", False)
    assert (line.label, line.position) == ("Kept", 4)
