"""The history as a file: its own right, the page's entries, hidden values only
said to have changed, and the download itself recorded."""

from __future__ import annotations

import csv
import io

import sqlalchemy as sa
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.deps import get_db
from dotmac_kernel.host_app import MODULES_ATTR
from dotmac_settings_admin.history import (
    EXPORT,
    LEFT_OUT,
    READ,
    READ_GONE,
    SHOWN,
    changes_text,
)
from sqlalchemy.orm import Session

from tests.unit.test_audit_history import (  # noqa: F401
    _client,
    _setup,
    _Source,
    engine,
)

_DETAILS = {
    "changes": [
        {"field": "name", "old": "Made-up A", "new": "Made-up B"},
        {"field": "pay", "old": "111111", "new": "222222", "private": True},
        {"field": "note", "old": "x", "new": "Elsewhere"},
    ]
}


def test_a_hidden_value_is_only_said_to_have_changed() -> None:
    said = changes_text("zz.records", _DETAILS, masked="changed")
    assert "pay: changed" in said
    assert "222222" not in said


def test_a_field_the_reader_may_not_open_is_left_out() -> None:
    said = changes_text(
        "zz.records",
        _DETAILS,
        masked="changed",
        field=lambda name: LEFT_OUT if name == "note" else SHOWN,
    )
    assert "Elsewhere" not in said and "note" not in said
    assert "Made-up B" in said


class _Downloader(_Source):
    permissions = frozenset({READ, READ_GONE, EXPORT})


class _NoGone(_Source):
    permissions = frozenset({READ, EXPORT})


def test_reading_the_history_alone_does_not_download_it(tmp_path, engine) -> None:  # noqa: F811
    (tmp_path / "shell.html").write_text("{% block admin_content %}{% endblock %}")
    assert (
        _client(tmp_path, engine).get("/modules/admin/history/export").status_code
        == 403
    )


def test_the_file_holds_the_pages_entries_and_is_recorded(tmp_path, engine) -> None:  # noqa: F811
    (tmp_path / "shell.html").write_text("{% block admin_content %}{% endblock %}")
    client = _client(tmp_path, engine, source=_Downloader())

    def committing():
        # as the app's own get_db does: the download's line is kept
        with Session(engine) as db:
            yield db
            db.commit()

    modules = getattr(client.app.state, MODULES_ATTR)
    modules.dependency_overrides[get_db] = committing
    answer = client.get("/modules/admin/history/export")
    assert answer.status_code == 200, answer.text
    assert "Cara" in answer.text and "Elsewhere" not in answer.text
    assert "pay: changed" in answer.text and "222222" not in answer.text
    header, *rows = csv.reader(io.StringIO(answer.text.lstrip("\ufeff")))
    who, kept = header.index("Who"), header.index("Kept id")
    assert kept == who + 1
    assert ("Cara", "p") in {(row[who], row[kept]) for row in rows}
    with Session(engine) as db:
        line = db.scalars(
            sa.select(AuditEvent).where(AuditEvent.action == "list.export")
        ).one()
    assert line.entity_id == "audit_history"


def test_a_line_not_on_the_page_is_not_in_the_file(tmp_path, engine) -> None:  # noqa: F811
    (tmp_path / "shell.html").write_text("{% block admin_content %}{% endblock %}")
    client = _client(tmp_path, engine, source=_NoGone())
    assert "Cara" not in client.get("/modules/admin/history").text
    answer = client.get("/modules/admin/history/export")
    assert answer.status_code == 200 and "Cara" not in answer.text
