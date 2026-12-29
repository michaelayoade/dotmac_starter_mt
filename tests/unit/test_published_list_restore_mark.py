"""No published list goes out without a restore mark (D-2406).

Written new, not run. The composition is one without Integration: nothing is
bound. Stand-ins: the change list's page and summary, the caller.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_billing import daily_total_feed
from dotmac_kernel import app_health, models, resource_api, source_applications
from dotmac_kernel import app_keys as ak
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.models_platform import PlatformAuditEvent
from dotmac_kernel.settings_models import DomainSetting
from fastapi import HTTPException
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

_NOW = datetime(2026, 12, 29, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _installation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv(ak.DIR_ENV_VAR, str(tmp_path / "keys"))
    monkeypatch.setenv(ak.NAME_ENV_VAR, "testapp")
    monkeypatch.setenv(ak.DATABASE_ENV_VAR, f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.delenv(ak.WEB_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(ak.WORKER_FILE_ENV_VAR, raising=False)
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    monkeypatch.setattr(resource_api, "_FEED_MARK", [])
    for hooks in ("_restore_hooks", "_mark_hooks", "_link_end_hooks"):
        monkeypatch.setattr(ak, hooks, [])
    page = SimpleNamespace(as_dict=lambda: {"items": []})
    monkeypatch.setattr(resource_api, "changes_page", lambda *a, **k: page)
    monkeypatch.setattr(resource_api, "summarize", lambda *a, **k: page)


@pytest.fixture
def db(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    ak.key_checks.create(engine)
    for model in (
        DomainSetting,
        PlatformAuditEvent,
        models.AuthSession,
        models.OneTimeLink,
        CommunicationDispatch,
    ):
        model.__table__.create(engine)
    ak.create()
    with Session(engine) as session:
        yield session


def _ask(db, road: str):
    router = resource_api.publish_router(
        daily_total_feed.DECLARATION,
        fields=lambda db, principal: daily_total_feed._FIELDS,
    )
    name = daily_total_feed.RESOURCE
    paths = {
        "changes": resource_api.feed_path(name),
        "summary": f"/api/v1/{name}/summary",
        "health": f"/api/v1/{name}/health",
    }
    (route,) = (one for one in router.routes if one.path == paths[road])
    said = {"window_from": _NOW, "window_to": _NOW} if road == "summary" else {}
    return route.endpoint(db=db, principal=None, **said)


def _confirmed(*, apply: bool = True) -> None:
    with ak._database() as connection:
        token = ak.pause_of(connection).token
    ak.confirm_restore(pause=token, access_checked=True, apply=apply)


def _sent_mark(answer) -> str:
    return answer.headers[resource_api.RESTORE_HEADER]


def test_a_list_goes_out_with_the_installations_mark(db) -> None:
    mark = ak.file_mark()
    assert mark
    for road in ("changes", "summary"):
        assert _sent_mark(_ask(db, road)) == mark


@pytest.mark.parametrize("road", ["changes", "summary"])
def test_a_paused_database_serves_no_list_and_says_so(db, road: str) -> None:
    ak.pause(datetime(2026, 12, 27, tzinfo=UTC))
    db.expire_all()
    with pytest.raises(HTTPException) as refused:
        _ask(db, road)
    assert refused.value.status_code == 503
    assert _ask(db, "health")["stopped"] is True


@pytest.mark.parametrize("damage", ["missing", "not a mark"])
@pytest.mark.parametrize("road", ["changes", "summary"])
def test_no_list_goes_out_without_a_mark(db, road: str, damage: str) -> None:
    path = ak.key_dir() / "web" / "restore.mark"
    path.unlink()
    if damage != "missing":
        path.write_text("no")
    with pytest.raises(HTTPException) as refused:
        _ask(db, road)
    assert refused.value.status_code == 503
    said = _ask(db, "health")
    assert (said["restore"], said["stopped"]) == ("", True)


def test_after_the_confirmation_the_new_mark_goes_out(db) -> None:
    before = ak.file_mark()
    ak.pause(datetime(2026, 12, 27, tzinfo=UTC))
    _confirmed()  # by hand: nothing else wrote a mark (D-2415)
    db.expire_all()
    sent = _sent_mark(_ask(db, "changes"))
    assert sent == ak.file_mark() != before
    assert json.loads(_ask(db, "changes").body) == {"items": []}


def test_with_integration_the_mark_confirmed_there_still_stops(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_integration import copying

    # stand-in: the setting that holds the mark confirmed there
    held = [""]
    monkeypatch.setattr(copying, "resolve", lambda db, spec, **_: held[0])
    tenant = uuid.uuid4()
    assert copying.restore_state(db, tenant) == (ak.file_mark(), False)
    held[0] = "mark-confirmed-before"
    assert copying.restore_state(db, tenant) == (ak.file_mark(), True)


def test_with_integration_and_no_mark_nothing_goes_out(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_integration import copying

    monkeypatch.setattr(copying, "resolve", lambda db, spec, **_: "")
    (ak.key_dir() / "web" / "restore.mark").unlink()
    assert copying.restore_state(db, uuid.uuid4()) == ("", True)


def test_app_health_says_the_lists_are_closed_and_the_command_opens_them(db) -> None:
    context = app_health.HealthContext(None, db, uuid.uuid4())
    assert [line.name for line in app_health._after_restore(context)] == [
        "outside work"
    ]
    (ak.key_dir() / "web" / "restore.mark").unlink()
    said = app_health._after_restore(context)[-1]
    assert (said.name, said.state) == ("published lists", app_health.NOT_WORKING)
    assert "dotmac-app-key pause" in said.value
    db.rollback()
    ak.pause()
    with ak._database() as connection:
        token = ak.pause_of(connection).token
    ak.confirm_restore(pause=token, access_checked=True, apply=True)
    db.expire_all()
    assert ak.file_mark()
    assert _sent_mark(_ask(db, "changes")) == ak.file_mark()


def test_a_database_found_put_back_by_ensure_gets_a_new_mark(db) -> None:
    before = ak.file_mark()
    db.execute(update(ak.key_checks).values(database_mark="1234:5678:9"))
    db.commit()
    ak.ensure()  # pauses it, with no backup's time
    _confirmed()
    db.expire_all()
    assert _sent_mark(_ask(db, "changes")) == ak.file_mark() != before


def test_a_pause_as_a_precaution_keeps_its_mark(db) -> None:
    before = ak.file_mark()
    ak.pause()
    _confirmed()
    assert ak.file_mark() == before


def test_a_dry_run_writes_no_mark(db) -> None:
    before = ak.file_mark()
    ak.pause(datetime(2026, 12, 27, tzinfo=UTC))
    _confirmed(apply=False)
    assert ak.file_mark() == before


def test_with_integration_the_new_mark_is_the_confirmed_one(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_integration import copying

    models.Tenant.__table__.create(db.get_bind())
    db.add(models.Tenant(id=uuid.uuid4(), slug="one", name="One"))
    db.commit()
    held = [ak.file_mark()]
    # stand-ins: the setting that holds the confirmed mark, and its registries
    monkeypatch.setattr(copying, "resolve", lambda db, spec, **_: held[0])
    monkeypatch.setattr(
        copying, "_record_mark", lambda db, tenant, found, **_: held.append(found)
    )
    monkeypatch.setattr(copying, "_declarations", lambda: None)
    monkeypatch.setattr(ak, "_mark_hooks", [copying.confirm_marks])
    ak.pause(datetime(2026, 12, 27, tzinfo=UTC))
    _confirmed()
    assert held[-1] == ak.file_mark() != held[0]
