"""The agent against a made-up control plane: what it refuses, what it reports,
and what survives the control plane being away or a bad update.
"""

from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
import time
import zipapp
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotmac_deploy_agent import keys, launcher, run, update
from dotmac_deploy_agent import order as orders
from dotmac_deploy_agent.agent import finish_report
from dotmac_deploy_agent.cli import build
from dotmac_deploy_agent.config import load
from dotmac_deploy_agent.keys import fingerprint
from dotmac_deploy_agent.refusal import Refusal
from dotmac_deploy_agent.server_cli import Commands, main

from tests.unit.deploy_agent_support import (
    COMMIT,
    NEW,
    OLD,
    SECRET_TEXT,
    SERVER_ID,
    Bench,
)


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(tmp_path, monkeypatch)


def _run(bench: Bench, *envelopes: dict) -> None:
    bench.cp.orders = list(envelopes)
    agent = bench.agent()
    agent.cycle()
    agent.wait()


def _steps(bench: Bench) -> list[tuple[str, str]]:
    return [(r["step"], r["state"]) for r in bench.cp.reports if r["kind"] == "step"]


FINISH_FIELDS = set(finish_report(1, "succeeded"))


# ── what is carried out ──


def test_a_deploy_reports_its_steps_and_what_it_did(bench: Bench) -> None:
    _run(bench, bench.cp.order("deploy"))
    (finish,) = (r for r in bench.cp.reports if r["kind"] == "finish")
    assert set(finish) == FINISH_FIELDS | {"kind"}
    assert (finish["result"], finish["running_image"]) == ("succeeded", NEW)
    assert finish["database_changed"] is True
    assert finish["backup_ref"] == "backup-1" and finish["backup_time"]
    assert finish["prepare_id"] is None and finish["measured"] is None
    assert ("migrate", "started") in _steps(bench)
    assert _steps(bench)[-1] == ("switch", "done")
    assert set(bench.cp.reports[0]) == {
        "kind",
        "order_number",
        "step",
        "state",
        "time",
    }
    ((operation, fields),) = bench.requests()
    assert operation == "deploy"
    assert fields == {
        "image": NEW,
        "source_commit": COMMIT,
        "expected_running_image": OLD,
        "values": {},
        "prepare_id": "p1",
        "closes_app": False,
        "confirm_seconds": 0,
    }


def test_values_reach_the_engine_on_its_input_only(bench: Bench) -> None:
    _run(bench, bench.cp.order("prepare", values={"ADDRESS": "app.example"}))
    assert bench.requests()[0][1]["values"] == {"ADDRESS": "app.example"}
    assert "app.example" not in json.dumps(bench.calls())
    kept = (bench.server.agent_dir / "journal.json").read_text()
    assert "app.example" not in kept


def test_prepare_says_what_the_person_will_be_shown(bench: Bench) -> None:
    _run(bench, bench.cp.order("prepare"))
    finish = bench.cp.reports[-1]
    assert (finish["prepare_id"], finish["closes_app"]) == ("p1", False)
    assert (finish["measured"], finish["free_space"]) == ({"backup": 1.0}, 5)
    assert finish["database_changed"] is False and finish["backup_ref"] is None


def test_report_names_the_running_image_and_changes_nothing(bench: Bench) -> None:
    _run(bench, bench.cp.order("report", expected_running_image=None))
    assert bench.cp.reports[-1]["running_image"] == OLD
    assert bench.changes() == []


def test_contact_says_what_runs_and_how_much_room_there_is(bench: Bench) -> None:
    _run(bench)
    (contact,) = bench.cp.contacts
    assert set(contact) == {"agent_version", "free_disk", "free_memory", "running"}
    assert contact["running"] == {"erp": OLD} and contact["free_disk"] > 0


@pytest.mark.parametrize(
    ("mode", "result", "running"),
    [("fail", "went_back", OLD), ("needs-choice", "needs_choice", None)],
)
def test_a_failed_deploy_is_reported_as_the_engine_left_it(
    bench: Bench, mode: str, result: str, running: str | None
) -> None:
    bench.mode(mode)
    _run(bench, bench.cp.order("deploy"))
    assert bench.cp.finishes() == [(result, None)]
    assert bench.cp.reports[-1]["running_image"] == running


def test_go_back_try_again_and_restore_reach_the_engine(bench: Bench) -> None:
    bench.state(current={"image": NEW}, previous={"image": OLD})
    _run(bench, bench.cp.order("go_back", expected_running_image=NEW))
    assert bench.cp.finishes()[-1] == ("succeeded", None)
    assert bench.requests()[-1] == ["go_back", {"expected_running_image": NEW}]
    run = {"id": "r1", "status": "needs-choice", "old": {"image": OLD}}
    kept = {"ref": "backup-1", "backup_at": 1, "reopened_at": None}
    bench.state(current={"image": OLD}, run=run, restorable=kept)
    closed = {"expected_running_image": None}
    _run(bench, bench.cp.order("restore", backup_ref="other", **closed))
    assert bench.cp.finishes()[-1] == ("refused", "backup_ref")
    _run(bench, bench.cp.order("restore", **closed))
    assert bench.cp.finishes()[-1] == ("succeeded", None)
    assert bench.requests()[-1] == [
        "restore",
        {"backup_ref": "backup-1", "expected_running_image": ""},
    ]


@pytest.mark.parametrize("operation", ["back_up", "rehearse_backup"])
def test_an_order_the_engine_cannot_do_yet_is_answered(
    bench: Bench, operation: str
) -> None:
    _run(bench, bench.cp.order(operation))
    assert bench.cp.finishes() == [("refused", "unsupported")]


# ── what is refused: always answered, never run ──


def _refused(bench: Bench, envelope: dict, code: str) -> None:
    _run(bench, envelope)
    assert bench.changes() == []
    assert bench.cp.finishes() == [("refused", code)]
    assert bench.cp.reports[-1]["running_image"] is None


def test_the_same_order_again_gets_its_answer_again_and_runs_once(
    bench: Bench,
) -> None:
    envelope = bench.cp.order("deploy")
    _run(bench, envelope)
    first = bench.cp.reports[-1]
    bench.state(current={"image": OLD})
    _run(bench, envelope)
    assert bench.operations() == ["deploy"]
    assert bench.cp.reports[-1] == first


def test_a_lower_or_altered_number_is_already_used(bench: Bench) -> None:
    older, newer = bench.cp.order("deploy"), bench.cp.order("prepare")
    _run(bench, newer)
    _run(bench, older)
    altered = bench.cp.order("deploy", order_number=2)
    _run(bench, altered)
    assert bench.operations() == ["prepare"]
    assert bench.cp.finishes()[1:] == [("refused", "number_already_used")] * 2


def test_an_order_accepted_and_then_lost_is_not_run_later(bench: Bench) -> None:
    envelope = bench.cp.order("deploy")
    data, key = orders.verified(envelope, bench.server.order_keys)
    bench.agent().journal.accept(key, 1, orders.digest(data))
    _refused(bench, envelope, "interrupted")


def test_an_unsigned_order_is_not_read(bench: Bench) -> None:
    envelope = bench.cp.order("deploy")
    _refused(bench, {"payload": envelope["payload"]}, "order_unsigned")
    _run(bench, envelope)  # the real one is still good
    assert bench.operations() == ["deploy"]


def test_an_order_signed_by_someone_else_is_refused(bench: Bench) -> None:
    signed = bench.cp.order("deploy")
    document = json.loads(base64.b64decode(signed["payload"]))
    forged = bench.cp.sign(document, Ed25519PrivateKey.generate())
    _refused(bench, forged, "order_signature")


def test_a_changed_order_is_refused(bench: Bench) -> None:
    signed = bench.cp.order("deploy")
    payload = base64.b64decode(signed["payload"]).replace(b'"erp"', b'"sub"')
    changed = {**signed, "payload": base64.b64encode(payload).decode()}
    _refused(bench, changed, "order_signature")


def test_another_servers_order_is_refused(bench: Bench) -> None:
    other = "00000000-0000-0000-0000-000000000008"
    assert other != SERVER_ID
    _refused(bench, bench.cp.order("deploy", server_id=other), "order_wrong_server")


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"environment": "sub"}, "environment_not_allowed"),
        ({"expected_running_image": NEW}, "running_image"),
        (
            {"not_after": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()},
            "order_expired",
        ),
        (
            {"issued_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()},
            "order_from_the_future",
        ),
    ],
)
def test_a_signed_order_the_server_will_not_carry_out(
    bench: Bench, changes: dict, code: str
) -> None:
    bench.state("sub", current={"image": OLD})
    _run(bench, bench.cp.order("deploy", **changes))
    assert bench.cp.finishes() == [("refused", code)]
    assert bench.current() == OLD


@pytest.mark.parametrize(
    "changes",
    [
        {"operation": "shell"},
        {"operation": "read_file"},
        {"image": "--privileged@sha256:" + "2" * 64},
        {"image": "registry.example/app:latest"},
        {"image": None},
        {"source_commit": "main"},
        {"environment": "erp; id"},
        {"environment": "../../etc"},
        {"environment": "erp_2"},
        {"values": {"A": "x\ny"}},
        {"values": {"A": ["x"]}},
        {"values": {"A B": "x"}},
        {"backup_ref": "../x"},
        {"command": "id"},
    ],
)
def test_nothing_outside_the_fixed_fields_is_an_order(
    bench: Bench, changes: dict
) -> None:
    changes = dict(changes)
    operation = changes.pop("operation", "deploy")
    _refused(bench, bench.cp.order(operation, **changes), "order_malformed")
    assert bench.calls("docker-calls") == []


def test_tool_output_never_leaves_the_server(bench: Bench) -> None:
    bench.mode("refuse:signature")
    _run(bench, bench.cp.order("prepare"))
    bench.mode("fail")
    _run(bench, bench.cp.order("deploy"))
    assert ("refused", "signature") in bench.cp.finishes()
    assert SECRET_TEXT not in json.dumps([bench.cp.reports, bench.cp.contacts])


# ── the control plane away, and crashes ──


def test_a_long_order_does_not_stop_the_contact(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_STEP_SECONDS", "0.5")
    bench.cp.orders = [bench.cp.order("deploy")]
    agent = bench.agent()
    agent.cycle()
    bench.cp.orders = []
    agent.cycle()  # returns while the engine still works
    assert agent.busy() and len(bench.cp.contacts) == 2
    agent.wait()
    assert bench.cp.finishes() == [("succeeded", None)]


def test_reports_wait_while_the_control_plane_is_away(bench: Bench) -> None:
    agent = bench.agent()
    bench.cp.away = True
    agent.handle(bench.cp.order("deploy"))  # it went away after the order
    agent.wait()
    assert bench.cp.reports == [] and bench.current() == NEW
    with pytest.raises(Refusal, match="cp_unreachable"):
        agent.cycle()
    waiting = len(agent.journal.pending())
    assert waiting > 2
    bench.cp.away = False
    bench.agent().cycle()  # a restarted agent sends what is on disk
    assert len(bench.cp.reports) == waiting
    assert bench.cp.reports[-1]["kind"] == "finish"
    assert bench.cp.finishes() == [("succeeded", None)]
    assert agent.journal.pending() == []


def test_a_report_refused_for_good_is_set_aside(bench: Bench) -> None:
    bench.cp.refuse_reports = 409
    _run(bench, bench.cp.order("prepare"))
    agent = bench.agent()
    assert agent.journal.pending() == []
    assert len(list((bench.server.agent_dir / "rejected").iterdir())) == 1


def test_a_report_the_control_plane_cannot_take_yet_is_kept(bench: Bench) -> None:
    bench.cp.refuse_reports = 503
    _run(bench, bench.cp.order("prepare"))
    assert len(bench.agent().journal.pending()) == 1


def test_an_engine_killed_mid_deploy_is_resumed_and_reported(bench: Bench) -> None:
    bench.mode("die:migrate")  # the engine dies with its step on disk
    _run(bench, bench.cp.order("deploy"))
    assert bench.operations() == ["deploy", "resume"]
    assert bench.cp.finishes() == [("succeeded", None)]


def test_a_crash_before_the_engine_started_is_not_run_later(bench: Bench) -> None:
    order = bench.cp.order("deploy")
    data, key = orders.verified(order, bench.server.order_keys)
    agent = bench.agent()
    agent.journal.accept(key, 1, orders.digest(data))
    agent.journal.begin(
        "erp",
        {
            "order": orders.read(data).as_json(),
            "run": "1-0",
            "offset": 0,
            "run_before": None,
            "started_at": time.time(),
            "stepped": False,
            "report": None,
            "attempts": 0,
            "retry_at": 0.0,
        },
    )
    _run(bench, order)
    assert bench.changes() == []
    assert set(bench.cp.finishes()) == {("refused", "interrupted")}


# ── updating the agent ──


def _installed(bench: Bench) -> Path:
    folder = update.releases(bench.server)
    (folder / "old.py").write_text("import time\ntime.sleep(60)\n")
    update.switch(folder, "old.py")
    (bench.root / "new-agent.py").write_text("import time\ntime.sleep(60)\n")
    return folder


def _update(bench: Bench) -> None:
    with pytest.raises(SystemExit):
        _run(bench, bench.cp.order("update_agent"))


@pytest.mark.parametrize("signed", [{}, {NEW: "practice.pub"}])
def test_an_unsigned_or_practice_signed_agent_is_refused(
    bench: Bench, signed: dict
) -> None:
    folder = _installed(bench)
    bench.signatures(signed)
    _run(bench, bench.cp.order("update_agent"))
    assert bench.cp.finishes() == [("refused", "signature")]
    assert os.readlink(folder / "current") == "old.py"
    assert not [c for c in bench.calls("docker-calls") if c[0] in ("create", "cp")]


def test_an_agent_from_another_commit_is_refused(bench: Bench) -> None:
    folder = _installed(bench)
    bench.signatures({NEW: "our-build.pub"})
    (bench.root / "label").write_text("b" * 40)
    _run(bench, bench.cp.order("update_agent"))
    assert bench.cp.finishes() == [("refused", "image_label")]
    assert os.readlink(folder / "current") == "old.py"


def test_a_new_agent_that_makes_no_contact_returns_to_the_old(bench: Bench) -> None:
    folder = _installed(bench)
    bench.signatures({NEW: "our-build.pub"})
    _update(bench)
    candidate = os.readlink(folder / "current")
    assert candidate != "old.py"
    now = [time.time()]
    started: list[Path] = []

    def command(release: Path) -> list[str]:
        started.append(release)
        return [sys.executable, str(release)]

    def sleep(_: float) -> None:
        now[0] += 120

    code = launcher.supervise(bench.server, command, clock=lambda: now[0], sleep=sleep)
    assert code != 0 and started[0].name == candidate
    assert os.readlink(folder / "current") == "old.py"
    bench.agent().cycle()  # the old one, back, says so
    assert bench.cp.finishes() == [("went_back", None)]
    assert update.state(bench.server) is None


def test_contact_within_five_minutes_keeps_the_new_agent(bench: Bench) -> None:
    folder = _installed(bench)
    bench.signatures({NEW: "our-build.pub"})
    _update(bench)
    bench.cp.orders = []
    bench.agent().cycle()
    assert update.state(bench.server) is None
    assert bench.cp.finishes() == [("succeeded", None)]
    later = time.time() + 3600
    assert not update.revert_if_overdue(bench.server, lambda: later)
    assert os.readlink(folder / "current") != "old.py"


def test_the_control_plane_away_past_the_deadline_takes_the_update_back(
    bench: Bench,
) -> None:
    folder = _installed(bench)
    bench.signatures({NEW: "our-build.pub"})
    _update(bench)
    bench.cp.away = True
    with pytest.raises(Refusal):
        bench.agent().cycle()
    assert update.revert_if_overdue(bench.server, lambda: time.time() + 301)
    assert os.readlink(folder / "current") == "old.py"


def test_the_agent_builds_into_one_file_that_runs(tmp_path: Path) -> None:
    source = Path(launcher.__file__).resolve().parents[1]
    built = tmp_path / "agent.pyz"
    zipapp.create_archive(
        source,
        built,
        main="dotmac_deploy_agent.cli:main",
        filter=lambda p: (
            "__pycache__" not in p.parts and p.parts[0] == "dotmac_deploy_agent"
        ),
    )
    done = subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, str(built), "--help"], capture_output=True, text=True
    )
    assert done.returncode == 0 and "run" in done.stdout


# ── the server's own commands ──


def _commands(bench: Bench, said: list[str]) -> Commands:
    return Commands(
        bench.path,
        owner_uid=os.getuid(),
        transport=lambda url, ca: bench.cp,
        say=said.append,
    )


def _server(bench: Bench, *argv: str) -> tuple[int, str]:
    said: list[str] = []
    code = main(["--server", str(bench.path), *argv], _commands(bench, said))
    return code, "\n".join(said)


def _unenrolled(bench: Bench) -> str:
    text = bench.path.read_text().replace(f'server_id = "{SERVER_ID}"\n', "")
    bench.path.write_text(text)
    return fingerprint(bench.cp.public)


ENROLL = ("enroll", "https://cp.example.invalid", "c1", "--key")


def test_adding_a_server_takes_the_whole_key_fingerprint(bench: Bench) -> None:
    ours = _unenrolled(bench)
    assert _server(bench, *ENROLL, ours)[0] == 0
    assert bench.cp.server_public is None  # dry run by default
    other = fingerprint(os.urandom(32))
    code, out = _server(bench, *ENROLL, other, "--execute")
    assert code == 2 and "order_key_differs" in out
    assert not load(bench.path, owner_uid=os.getuid()).server_id
    assert "key_fingerprint_invalid" in _server(bench, *ENROLL, ours[:20])[1]
    assert _server(bench, *ENROLL, ours, "--execute")[0] == 0
    assert load(bench.path, owner_uid=os.getuid()).server_id == SERVER_ID
    key = bench.server.agent_dir / "server.key"
    assert key.stat().st_mode & 0o077 == 0


def test_a_server_is_added_again_with_a_new_key_and_a_new_count(
    bench: Bench,
) -> None:
    _run(bench, bench.cp.order("report", expected_running_image=None))
    old = bench.key().public
    ours = fingerprint(bench.cp.public)
    assert "already_added" in _server(bench, *ENROLL, ours, "--execute")[1]
    assert _server(bench, *ENROLL, ours, "--again", "--execute")[0] == 0
    assert bench.key().public != old
    assert bench.agent().journal.read()["high_water"] == {}


def test_a_missing_server_key_is_not_replaced(bench: Bench) -> None:
    bench.agent()
    (bench.server.agent_dir / "server.key").unlink()
    assert _server(bench, "status")[0] == 0
    with pytest.raises(Refusal, match="server_key_missing"):
        build(bench.server, bench.cp)
    assert not (bench.server.agent_dir / "server.key").exists()


def test_only_the_server_adds_an_environment_or_changes_the_order_key(
    bench: Bench,
) -> None:
    folder = bench.root / "envs" / "sub"
    folder.mkdir(mode=0o755)
    (folder / "environment.toml").write_text("product = 'sub'\n")
    assert _server(bench, "allow", "sub", str(folder))[0] == 0
    assert "sub" not in bench.server.environments
    assert _server(bench, "allow", "sub", str(folder), "--execute")[0] == 0
    assert bench.server.environments["sub"] == folder
    other = base64.b64encode(os.urandom(32)).decode()
    assert _server(bench, "trust", other, "--execute")[0] == 0
    assert bench.server.order_keys == (base64.b64decode(other),)
    assert fingerprint(base64.b64decode(other)) in _server(bench, "status")[1]
    _refused(bench, bench.cp.order("deploy"), "order_signature")


def test_a_file_others_can_write_is_refused(bench: Bench) -> None:
    os.chmod(bench.path, 0o666)  # noqa: S103
    with pytest.raises(Refusal, match="server_file_unsafe"):
        _ = bench.server
    os.chmod(bench.path, 0o600)
    folder = bench.root / "envs" / "erp"
    os.chmod(folder, 0o777)  # noqa: S103
    assert "server_file_unsafe" in _server(bench, "allow", "erp", str(folder))[1]


def test_the_way_in_when_the_control_plane_is_gone(bench: Bench) -> None:
    bench.cp.away = True
    bench.state(current={"image": NEW}, previous={"image": OLD})
    bench.mode("")
    code, out = _server(bench, "go-back", "erp")
    assert code == 0 and "DRY RUN" in out and bench.changes() == []
    assert _server(bench, "go-back", "erp", "--execute")[0] == 0
    digest = "sha256:" + "2" * 64
    assert _server(bench, "deploy", "erp", digest, "--execute")[0] == 0
    assert [c[1] for c in bench.changes()] == ["go-back", "prepare", "deploy"]
    assert NEW in _server(bench, "status")[1]
    bench.cp.away = False
    bench.agent().cycle()
    assert bench.cp.contacts[-1]["running"] == {"erp": NEW}
    log = (bench.server.agent_dir / "local.log").read_text().splitlines()
    assert [line.split()[1] for line in log] == ["go-back", "deploy"]


def test_a_local_command_names_only_an_allowed_environment(bench: Bench) -> None:
    assert "environment_not_allowed" in _server(bench, "go-back", "sub")[1]


# ── the second review ──

OLDER = "registry.example/agent@sha256:" + "9" * 64


def _updated(bench: Bench) -> Path:
    folder = _installed(bench)
    bench.signatures({NEW: "our-build.pub", OLDER: "our-build.pub"})
    _update(bench)
    bench.cp.orders = []
    bench.agent().cycle()
    assert bench.cp.finishes() == [("succeeded", None)]
    return folder


@pytest.mark.parametrize(
    ("build_number", "code"),
    [("1", "older_agent"), ("2", "older_agent"), ("", "agent_build_missing")],
)
def test_an_older_agent_is_refused(bench: Bench, build_number: str, code: str) -> None:
    folder = _updated(bench)
    current = os.readlink(folder / "current")
    (bench.root / "build").write_text(build_number)
    _run(bench, bench.cp.order("update_agent", image=OLDER))
    assert bench.cp.finishes()[-1] == ("refused", code)
    assert os.readlink(folder / "current") == current


def test_only_the_server_goes_back_to_the_agent_before(bench: Bench) -> None:
    folder = _updated(bench)
    assert _server(bench, "agent-go-back")[0] == 0
    assert os.readlink(folder / "current") != "old.py"  # dry run
    assert _server(bench, "agent-go-back", "--execute")[0] == 0
    assert os.readlink(folder / "current") == "old.py"
    (bench.root / "build").write_text("3")
    _run(bench, bench.cp.order("update_agent", image=NEW))
    assert bench.cp.finishes()[-1] == ("refused", "older_agent")


def test_an_unsigned_image_is_never_pulled(bench: Bench) -> None:
    _installed(bench)
    _run(bench, bench.cp.order("update_agent"))
    assert not [c for c in bench.calls("docker-calls") if c[0] == "pull"]


def test_a_failed_switch_is_not_a_successful_update(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _installed(bench)
    bench.signatures({NEW: "our-build.pub"})

    def broken(*args: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(update, "switch", broken)
        _run(bench, bench.cp.order("update_agent"))
    assert bench.cp.finishes() == [("refused", "update_failed")]
    assert os.readlink(folder / "current") == "old.py"


def test_noted_but_never_switched_is_reported_as_gone_back(bench: Bench) -> None:
    """Power lost between writing the note and switching."""
    _installed(bench)
    pending = {
        "previous": "old.py",
        "candidate": "new.pyz",
        "deadline": time.time() + 300,
        "confirmed": False,
        "reverted": False,
        "order_number": 5,
        "image": NEW,
        "build": 2,
    }
    bench.key()
    update.save(bench.server, pending)
    _run(bench)
    assert bench.cp.finishes() == [("went_back", None)]


@pytest.mark.parametrize("trusted_again", [False, True])
def test_a_number_far_ahead_locks_nothing(bench: Bench, trusted_again: bool) -> None:
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    report = {"expected_running_image": None}
    _run(bench, bench.cp.order("report", order_number=2**62, not_after=past, **report))
    assert bench.cp.finishes() == [("refused", "number_too_far_ahead")]
    if trusted_again:
        other = base64.b64encode(os.urandom(32)).decode()
        assert _server(bench, "trust", other, "--execute")[0] == 0
    else:
        _run(bench, bench.cp.order("report", **report))
        assert bench.cp.finishes()[-1] == ("succeeded", None)


def test_each_order_key_counts_on_its_own(bench: Bench) -> None:
    report = {"expected_running_image": None}
    _run(bench, bench.cp.order("report", order_number=500, **report))
    bench.cp.key = Ed25519PrivateKey.generate()
    public = bench.cp.key.public_key().public_bytes_raw()
    encoded = base64.b64encode(public).decode()
    assert _server(bench, "trust", encoded, "--execute")[0] == 0
    _run(bench, bench.cp.order("report", order_number=3, **report))
    assert bench.cp.finishes()[-1] == ("succeeded", None)


def test_a_wrong_server_clock_is_said_to_be_wrong(bench: Bench) -> None:
    bench.cp.skew = -3600
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    _run(bench, bench.cp.order("deploy", not_after=past))
    assert bench.cp.finishes() == [("refused", "server_clock_wrong")]


def test_one_stuck_order_blocks_only_its_own_app(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = bench.root / "envs" / "sub"
    sub.mkdir(mode=0o755)
    (sub / "environment.toml").write_text("product = 'sub'\n")
    assert _server(bench, "allow", "sub", str(sub), "--execute")[0] == 0
    bench.state("sub", current={"image": OLD})
    monkeypatch.setenv("FAKE_STEP_SECONDS", "0.3")
    bench.cp.orders = [bench.cp.order("deploy")]
    agent = bench.agent()
    agent.cycle()
    bench.cp.orders = [
        bench.cp.order("prepare"),
        bench.cp.order("report", environment="sub", expected_running_image=None),
        bench.cp.order("update_agent"),
    ]
    agent.cycle()
    assert bench.cp.finishes() == [
        ("refused", "agent_busy"),
        ("succeeded", None),
        ("refused", "agent_busy"),  # not while an engine runs
    ]
    agent.wait()
    assert bench.operations() == ["deploy"]


def test_a_stuck_order_can_be_closed_on_the_server(bench: Bench) -> None:
    bench.state(current={"image": OLD}, run={"id": "r", "status": "running"})
    agent = bench.agent()
    agent.journal.begin(
        "erp",
        {
            "order": {"order_number": 1, "environment": "erp", "operation": "deploy"},
            "run": "1-0",
            "offset": 0,
            "run_before": None,
            "started_at": 0,
            "stepped": False,
            "report": None,
            "attempts": 1,
            "retry_at": time.time() + 3600,
        },
    )
    assert _server(bench, "close", "erp")[0] == 0
    assert agent.journal.inflight()
    assert _server(bench, "close", "erp", "--execute")[0] == 0
    assert agent.journal.inflight() == {}
    _run(bench)
    assert bench.cp.finishes() == [("abandoned", None)]


@pytest.mark.parametrize("unit_stop", [signal.SIGTERM, signal.SIGKILL])
def test_stopping_the_agent_does_not_cut_the_deploy_off(
    bench: Bench, unit_stop: signal.Signals
) -> None:
    """A real agent process, and a real signal to its whole process group."""
    bench.key()
    bench.cp.orders = [bench.cp.order("deploy")]
    script = bench.root / "one-agent.py"
    script.write_text(
        "import json, os, sys, time, pathlib\n"
        "from dotmac_deploy_agent.cli import build\n"
        "from dotmac_deploy_agent.config import load\n"
        "class ControlPlane:\n"
        "    skew = 0.0\n"
        "    def post(self, path, headers, body):\n"
        "        return 200, b''\n"
        "server = load(pathlib.Path(sys.argv[1]), owner_uid=os.getuid())\n"
        "agent = build(server, ControlPlane())\n"
        "agent.handle(json.loads(sys.argv[2]))\n"
        "time.sleep(60)\n"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    env["FAKE_STEP_SECONDS"] = "0.7"
    child = subprocess.Popen(  # noqa: S603  # nosec B603
        [sys.executable, str(script), str(bench.path), json.dumps(bench.cp.orders[0])],
        env=env,
        start_new_session=True,
    )
    journal = bench.agent().journal
    deadline = time.time() + 30
    while not journal.inflight() and time.time() < deadline:
        time.sleep(0.05)
    time.sleep(0.5)
    os.killpg(child.pid, unit_stop)
    child.wait()
    agent = bench.agent()  # the restarted one
    assert agent.busy()
    agent.wait()
    assert bench.current() == NEW
    assert bench.operations() == ["deploy"]  # followed, not run again
    assert bench.cp.finishes() == [("succeeded", None)]


@pytest.mark.parametrize(
    "document",
    [b"[" * 100_000 + b"]" * 100_000, b'{"order_number": 5, "operation": []}'],
)
def test_odd_input_does_not_end_the_agent(bench: Bench, document: bytes) -> None:
    signed = bench.cp.sign({})
    signature = bench.cp.key.sign(keys.ORDER_DOMAIN + document)
    signed = {
        "payload": base64.b64encode(document).decode(),
        "signature": base64.b64encode(signature).decode(),
    }
    _run(bench, signed, {"payload": signed["payload"]})
    assert bench.changes() == []


def test_an_order_that_started_is_never_called_refused(bench: Bench) -> None:
    bench.mode("late-refusal")
    _run(bench, bench.cp.order("deploy"))
    assert bench.cp.finishes() == [("abandoned", None)]


def test_an_abandoned_deploy_does_not_claim_the_database_is_unchanged(
    bench: Bench,
) -> None:
    bench.mode("late-refusal")
    _run(bench, bench.cp.order("deploy"))
    finish = bench.cp.reports[-1]
    assert (finish["result"], finish["database"]) == ("abandoned", "cannot_tell")
    assert finish["database_changed"] is True


@pytest.mark.parametrize(
    ("said", "database"),
    [("changed", "changed"), ("cannot_tell", "cannot_tell"), ("new-word", "cannot_tell")],
)
def test_the_report_says_which_of_three_about_the_database(
    bench: Bench, said: str, database: str
) -> None:
    bench.mode("database:" + said)
    _run(bench, bench.cp.order("deploy"))
    finish = bench.cp.reports[-1]
    assert (finish["database"], finish["database_changed"]) == (database, True)
    assert finish["restore_loses_work_since"].endswith("+00:00")


def test_only_a_code_goes_out_as_a_code(bench: Bench) -> None:
    bench.mode("refuse:password is hunter2")
    _run(bench, bench.cp.order("prepare"))
    assert bench.cp.finishes() == [("refused", "engine")]


@pytest.mark.parametrize("status", [404, 413])
def test_one_report_the_control_plane_cannot_take_holds_back_no_other(
    bench: Bench, status: int
) -> None:
    bench.cp.refuse_reports = status
    _run(bench, bench.cp.order("deploy"))
    assert bench.agent().journal.pending() == []


def test_old_agent_files_are_removed(bench: Bench) -> None:
    folder = _installed(bench)
    (folder / "ancient.pyz").write_text("")
    bench.signatures({NEW: "our-build.pub"})
    _update(bench)
    bench.cp.orders = []
    bench.agent().cycle()
    assert not (folder / "ancient.pyz").exists() and (folder / "old.py").exists()


def test_the_engine_log_is_bounded(tmp_path: Path) -> None:
    log = tmp_path / "engine.log"
    log.write_bytes(b"x" * (run.LOG_LIMIT + 1))
    run.bounded(log)
    assert not log.exists() and (tmp_path / "engine.log.1").exists()


def test_under_systemd_each_run_is_a_unit_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def record(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"active\n", b"")

    monkeypatch.setattr(run.subprocess, "run", record)
    monkeypatch.setenv("DOCKER_CONFIG", "/etc/dotmac-deploy/docker")
    runner = run.Runner(tmp_path / "runs", tmp_path / "log", run.SYSTEMD)
    runner.start("7-0", ["engine", "app"], b"{}")
    assert runner.alive("7-0")
    assert seen[0][0] == "systemd-run" and seen[0][-3:] == ["--", "engine", "app"]
    assert "dotmac-order-7-0.service" in seen[0] and seen[0][0] == "systemd-run"
    assert "show" in seen[1]
    # A unit starts clean: the registry login's folder is handed on.
    assert "DOCKER_CONFIG=/etc/dotmac-deploy/docker" in seen[0]


# ── the third look ──


@pytest.mark.parametrize(
    "number", [2**63 - 1, 2**63, 10**30, -1, 0, "7", 1.5, True, None]
)
def test_no_number_locks_the_server(bench: Bench, number: object) -> None:
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    report = {"expected_running_image": None}
    _run(
        bench,
        bench.cp.order("report", order_number=number, not_after=past, **report),
    )
    assert bench.agent().journal.read()["high_water"] == {}
    _run(bench, bench.cp.order("report", order_number=50, **report))
    assert bench.cp.finishes()[-1] == ("succeeded", None)


def test_the_servers_own_key_can_be_compared(bench: Bench) -> None:
    ours = _unenrolled(bench)
    code, out = _server(bench, *ENROLL, ours, "--execute")
    assert code == 0 and bench.cp.server_public is not None
    shown = f"server key: {fingerprint(bench.cp.server_public)}"
    assert shown in out
    assert shown in _server(bench, "status")[1]


def test_a_refused_update_is_answered_once(bench: Bench) -> None:
    _installed(bench)
    _run(bench, bench.cp.order("update_agent"))
    _run(bench)
    assert bench.cp.finishes() == [("refused", "signature")]


def test_a_late_systemd_run_is_unknown_not_refused(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = {"active": True}
    real = subprocess.run

    def systemd(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv[0] == "systemd-run":
            raise subprocess.TimeoutExpired(argv, 60)
        if argv[0] == "systemctl":
            word = "active" if state["active"] else "inactive"
            out = f"ActiveState={word}\nJob=\n".encode()
            return subprocess.CompletedProcess(argv, 0, out, b"")
        return real(argv, **kwargs)

    text = bench.path.read_text().replace('"process"', '"systemd"')
    bench.path.write_text(text)
    monkeypatch.setattr(run.subprocess, "run", systemd)
    bench.cp.orders = [bench.cp.order("deploy")]
    agent = bench.agent()
    agent.cycle()
    assert bench.cp.finishes() == []
    assert agent.journal.inflight()


def _two_apps(bench: Bench) -> None:
    sub = bench.root / "envs" / "sub"
    sub.mkdir(mode=0o755)
    (sub / "environment.toml").write_text("product = 'sub'\n")
    assert _server(bench, "allow", "sub", str(sub), "--execute")[0] == 0
    bench.state("sub", current={"image": OLD})


def test_a_second_apps_order_waits_and_follows(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_apps(bench)
    monkeypatch.setenv("FAKE_STEP_SECONDS", "0.3")
    bench.cp.orders = [
        bench.cp.order("deploy"),
        bench.cp.order("deploy", environment="sub"),
    ]
    agent = bench.agent()
    agent.cycle()
    bench.cp.orders = []
    assert bench.operations() == ["deploy"]  # nothing waits inside the engine
    assert ("waiting_for.erp", "started") in _steps(bench)
    agent.wait()
    assert bench.operations() == ["deploy", "deploy"]
    assert bench.cp.finishes() == [("succeeded", None)] * 2


def test_a_waiting_order_is_not_started_late(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_apps(bench)
    monkeypatch.setenv("FAKE_STEP_SECONDS", "0.5")
    soon = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    bench.cp.orders = [
        bench.cp.order("deploy"),
        bench.cp.order("deploy", environment="sub", not_after=soon),
    ]
    agent = bench.agent()
    agent.cycle()
    agent.wait()
    assert bench.operations() == ["deploy"]
    assert bench.current("sub") == OLD
    assert [r["result"] for r in bench.cp.reports if r["kind"] == "finish"] == [
        "succeeded",
        "failed_unchanged",
    ]
    assert ("refused.order_expired", "failed") in _steps(bench)


def test_the_deploy_unit_is_protected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def record(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(run.subprocess, "run", record)
    run.Runner(tmp_path / "runs", tmp_path / "log", run.SYSTEMD).start(
        "7-0", ["engine"], b"{}"
    )
    for protection in (
        "NoNewPrivileges=yes",
        "PrivateTmp=yes",
        "ProtectHome=read-only",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
    ):
        assert protection in seen[0]


def test_a_deploy_nobody_confirms_is_reported_twice_and_goes_back(
    bench: Bench,
) -> None:
    _run(bench, bench.cp.order("deploy", confirm_seconds=600))
    first = bench.cp.reports[-1]
    assert first["result"] == "succeeded" and first["confirm_by"]
    pending = {"by": time.time() - 1, "image": NEW}
    bench.state(current={"image": NEW}, previous={"image": OLD}, confirm=pending)
    bench.cp.away = True
    _run(bench)  # no control plane needed to go back
    bench.cp.away = False
    _run(bench)
    second = bench.cp.reports[-1]
    assert (second["order_number"], second["result"]) == (
        first["order_number"],
        "went_back",
    )
    assert second["running_image"] == OLD


def test_a_confirm_order_ends_the_wait(bench: Bench) -> None:
    _run(bench, bench.cp.order("deploy", confirm_seconds=600))
    _run(bench, bench.cp.order("confirm", expected_running_image=NEW))
    assert bench.cp.finishes() == [("succeeded", None), ("succeeded", None)]

