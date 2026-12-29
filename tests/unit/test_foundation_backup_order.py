"""`backup-run`, `backup-rehearse` and `backup-restore` execute only under a
signed order. No Docker: what would touch a server is replaced by a recorder.
All keys are made while the test runs."""

from __future__ import annotations

import contextlib
import errno
import gzip
import hashlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_deployment_foundation import (
    backup_health,
    backup_offsite,
    backup_order,
    cli,
    dataset_backup,
    dataset_rehearsal,
)
from dotmac_deployment_foundation.errors import PreconditionFailed, StepFailed
from dotmac_deployment_foundation.spec import load_backup

from tests.unit.foundation_backup_orders import DAY, Orders, new_key, stamp

SPEC = (
    '[backup]\nname = "shop"\n[[backup.datasets]]\ncode = "primary"\n'
    'kind = "postgres"\nretention_days = 7\n[backup.datasets.server]\n'
    'container = "c"\ndatabase = "shop"\nnot_empty = ["public.people"]\n'
)


class Reached(Exception):
    """A command got as far as touching a server."""


@pytest.fixture
def orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Orders:
    return Orders(tmp_path / "orders", monkeypatch)


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A declared product whose every way to a server is recorded."""
    spec = tmp_path / "backup.toml"
    spec.write_text(SPEC)
    root = tmp_path / "root"
    touched: list[str] = []

    def reach(name: str):  # type: ignore[no-untyped-def]
        def reached(*args: object, **kwargs: object) -> None:
            touched.append(name)
            raise Reached(name)

        return reached

    monkeypatch.setattr(cli, "_backup_docker", reach("docker"))
    monkeypatch.setattr(backup_offsite, "offsite_for", reach("second place"))

    def arguments(command: str, *more: str, order: str = "") -> list[str]:
        made = ["--descriptor", str(spec), command, "--environment", "test"]
        made += ["--root", str(root)]
        if command != "backup-restore":
            made += ["--dataset", "primary"]
        else:
            made += ["--secrets-dir", str(tmp_path / "secrets")]
        if order:
            made += ["--authorization", order]
        return [*made, *more]

    return SimpleNamespace(spec=spec, root=root, touched=touched, arguments=arguments)


COMMANDS = ["backup-run", "backup-rehearse", "backup-restore"]


def _kind(command: str) -> str:
    return "restore" if command == "backup-restore" else "standing"


def _refused(
    shop: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    command: str,
    order: str,
    *more: str,
) -> str:
    status = cli.main(shop.arguments(command, "--execute", *more, order=order))
    said = capsys.readouterr().err
    assert status == cli.EXIT_REFUSED, said
    assert shop.touched == [] and not shop.root.exists()
    return said


@pytest.mark.parametrize("command", COMMANDS)
def test_nothing_executes_without_an_order(
    command: str, orders: Orders, shop, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "signed backup order" in _refused(shop, capsys, command, "")


@pytest.mark.parametrize("command", COMMANDS)
def test_a_dry_run_needs_no_order(command: str, shop) -> None:
    assert cli.main(shop.arguments(command)) == cli.EXIT_OK
    assert shop.touched == []


@pytest.mark.parametrize("command", COMMANDS)
def test_a_good_order_lets_the_command_reach_the_server(
    command: str, orders: Orders, shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = orders.signed(_kind(command))
    with pytest.raises(Reached):
        cli.main(shop.arguments(command, "--execute", order=path))


def _unsigned(orders: Orders, kind: str) -> str:
    path = orders.signed(kind)
    Path(f"{path}.sig").unlink()
    return path


def _altered(orders: Orders, kind: str) -> str:
    path = orders.signed(kind)
    text = Path(path).read_text().replace('"shop"', '"shop" ')
    Path(path).write_text(text)
    return path


def _unlisted(orders: Orders, kind: str) -> str:
    stranger = new_key(orders.folder / "keys", "stranger")
    return orders.sign(orders.document(kind), key=stranger)


def _revoked(orders: Orders, kind: str) -> str:
    orders.revoke(orders.key)
    return orders.signed(kind)


def _other_namespace(orders: Orders, kind: str) -> str:
    return orders.sign(orders.document(kind), namespace="file")


def _twice(orders: Orders, kind: str) -> str:
    text = json.dumps(orders.document(kind))
    return orders.sign(text[:-1] + ', "product": "shop"}')


BAD = {
    "unsigned": _unsigned,
    "altered": _altered,
    "unlisted key": _unlisted,
    "revoked key": _revoked,
    "other namespace": _other_namespace,
    "repeated key": _twice,
    "extra key": lambda o, k: o.signed(k, extra=1),
    "other schema": lambda o, k: o.signed(k, schema="dotmac.backup-order/2"),
    "other product": lambda o, k: o.signed(k, product="other"),
    "other environment": lambda o, k: o.signed(k, environment="production"),
    "other kind": lambda o, k: o.signed("standing" if k == "restore" else "restore"),
    "not begun": lambda o, k: o.signed(k, not_before=stamp(time.time() + 60)),
    "run out": lambda o, k: o.signed(
        k,
        not_before=stamp(time.time() - 7200),
        not_after=stamp(time.time() - 60),
    ),
}


@pytest.mark.parametrize(
    ("command", "fault"),
    [
        (command, fault)
        for command in COMMANDS
        for fault in BAD
        # An ended standing order: the nightly backup alone carries on (below).
        if (command, fault) != ("backup-run", "run out")
    ],
)
def test_an_order_that_is_not_good_refuses(
    command: str,
    fault: str,
    orders: Orders,
    shop,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = BAD[fault](orders, _kind(command))
    assert "backup order refused" in _refused(shop, capsys, command, path)


def _signers_linked(orders: Orders) -> None:
    real = orders.folder / "elsewhere"
    (orders.trust / "allowed_signers").rename(real)
    (orders.trust / "allowed_signers").symlink_to(real)


TRUST_FAULTS = {
    "linked signers": _signers_linked,
    "writable signers": lambda o: (o.trust / "allowed_signers").chmod(0o666),
    "writable folder": lambda o: o.trust.chmod(0o777),
    "no signers": lambda o: (o.trust / "allowed_signers").unlink(),
    "empty signers": lambda o: o.enrol(),
    "three signers": lambda o: o.enrol(o.key, o.key, o.key),
    "signer of another use": lambda o: o.enrol(o.key, namespace="file"),
    "no revoked list": lambda o: (o.trust / "revoked_keys").unlink(),
    "damaged revoked list": lambda o: (o.trust / "revoked_keys").write_text("x\n"),
}


@pytest.mark.parametrize("fault", TRUST_FAULTS)
def test_trust_files_that_could_be_wrong_refuse(
    fault: str, orders: Orders, shop, capsys: pytest.CaptureFixture[str]
) -> None:
    path = orders.signed()
    TRUST_FAULTS[fault](orders)
    assert "backup order refused" in _refused(shop, capsys, "backup-run", path)


def test_trust_files_of_another_owner_refuse(
    orders: Orders,
    shop,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backup_order, "TRUSTED_UID", backup_order.TRUSTED_UID + 1)
    said = _refused(shop, capsys, "backup-run", orders.signed())
    assert "is not owned by" in said


def test_the_spare_key_signs_too(orders: Orders) -> None:
    spare = new_key(orders.folder / "keys", "spare")
    orders.enrol(orders.key, spare)
    path = orders.sign(orders.document(), key=spare)
    order = backup_order.load_order(
        path, kind="standing", product="shop", environment="test"
    )
    assert order.order_id.startswith("test-")


def test_a_restore_order_lasts_a_day_at_most(
    orders: Orders, shop, capsys: pytest.CaptureFixture[str]
) -> None:
    path = orders.signed("restore", not_after=stamp(time.time() + DAY + 600))
    said = _refused(shop, capsys, "backup-restore", path)
    assert "at most one day" in said


@pytest.mark.parametrize(
    ("runs", "more"),
    [
        ({"primary": "primary_1"}, ("--dataset", "primary", "--run", "primary_2")),
        ({"another": "another_1"}, ("--dataset", "primary")),
    ],
)
def test_a_restore_is_of_what_the_order_names(
    runs: dict[str, str],
    more: tuple[str, ...],
    orders: Orders,
    shop,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = orders.signed("restore", runs=runs)
    said = _refused(shop, capsys, "backup-restore", path, *more)
    assert "the order" in said


def test_the_command_refuses_another_server_before_locks_and_fetching(
    orders: Orders,
    shop,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(dataset_rehearsal, "server_identity", lambda *a: "333")
    said = _refused(shop, capsys, "backup-restore", orders.signed("restore"))
    assert "not the server the order names" in said


@pytest.mark.parametrize("far", [False, True])
def test_the_list_names_runs_and_server_without_an_order(
    far: bool,
    shop,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Far:
        def listing(self, log: object) -> tuple[float, dict[str, object]]:
            name = "primary_9.dmbackup.json"
            return 0.0, {name: {"record": {"holds": []}}}

    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(dataset_rehearsal, "server_identity", lambda *a: "222")
    monkeypatch.setattr(backup_offsite, "offsite_for", lambda *a, **k: Far())
    monkeypatch.setattr(
        dataset_backup,
        "manifests",
        lambda folder: [(folder / "primary_1.dmbackup.json", MANIFEST)],
    )
    more = ("--list", "--from-offsite") if far else ("--list",)
    assert cli.main(shop.arguments("backup-restore", *more)) == cli.EXIT_OK
    said = capsys.readouterr().out
    assert f"primary_{9 if far else 1}.dmbackup.json" in said
    assert "is 222" in said


def _ended() -> dict[str, str]:
    now = time.time()
    return {"not_before": stamp(now - 7200), "not_after": stamp(now - 60)}


def test_an_ended_standing_order_carries_on_for_the_backup_alone(
    orders: Orders,
) -> None:
    standing = orders.signed("standing", **_ended())
    restore = orders.signed("restore", **_ended())
    where: dict[str, Any] = {"product": "shop", "environment": "test"}
    with pytest.raises(PreconditionFailed, match="run out"):
        backup_order.load_order(standing, kind="standing", **where)
    backup = where | {"scheduled_backup": True}
    assert backup_order.load_order(standing, kind="standing", **backup).run_out
    with pytest.raises(PreconditionFailed, match="run out"):
        backup_order.load_order(restore, kind="restore", **backup)


def test_an_ended_order_lets_the_backup_reach_the_server(
    orders: Orders, shop, capsys: pytest.CaptureFixture[str]
) -> None:
    path = orders.signed(**_ended())
    with pytest.raises(Reached):
        cli.main(shop.arguments("backup-run", "--execute", order=path))
    assert "nothing old is removed" in capsys.readouterr().out


#: Each is wrong in one way besides its end date.
ENDED_AND_BAD = {
    "unsigned": _unsigned,
    "altered": _altered,
    "unlisted key": _unlisted,
    "revoked key": _revoked,
    "other product": lambda o, k: o.signed(k, product="other"),
    "other environment": lambda o, k: o.signed(k, environment="x"),
    "other kind": lambda o, k: o.signed("restore"),
}


@pytest.mark.parametrize("fault", ENDED_AND_BAD)
def test_an_ended_order_that_is_wrong_in_another_way_stops_the_backup(
    fault: str,
    orders: Orders,
    shop,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain = orders.document

    def ended(kind: str = "standing", **changes: Any) -> dict[str, Any]:
        return plain(kind, **(_ended() | changes))

    monkeypatch.setattr(orders, "document", ended)
    path = ENDED_AND_BAD[fault](orders, "standing")
    said = _refused(shop, capsys, "backup-run", path)
    assert "backup order refused" in said and "it has run out" not in said


@pytest.mark.parametrize("command", ["backup-rehearse", "backup-restore"])
def test_carrying_on_is_for_the_backup_alone(
    command: str, orders: Orders, shop, capsys: pytest.CaptureFixture[str]
) -> None:
    path = orders.signed(_kind(command), **_ended())
    assert "run out" in _refused(shop, capsys, command, path)


@pytest.mark.parametrize("ended", [False, True])
def test_a_backup_records_its_orders_end_and_removes_nothing_once_it_ran_out(
    ended: bool,
    orders: Orders,
    shop,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    removed: list[str] = []
    recorded: list[dict[str, Any]] = []

    def run(*, after, **_):  # type: ignore[no-untyped-def]
        after(None)
        return SimpleNamespace(holds=[], manifest_path=tmp_path, manifest={})

    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(cli, "_clear_rehearsals", lambda docker, folder: 0)
    monkeypatch.setattr(backup_offsite, "offsite_for", lambda *a, **k: None)
    monkeypatch.setattr(dataset_backup, "run_backup", run)
    monkeypatch.setattr(
        backup_offsite, "apply_retention", lambda *a, **k: removed.append("x") or []
    )
    monkeypatch.setattr(
        backup_health,
        "report_attempt",
        lambda folder, offsite, **facts: recorded.append(facts),
    )
    end = int(time.time()) + (-60 if ended else 90 * DAY)
    path = orders.signed(not_before=stamp(end - 100 * DAY), not_after=stamp(end))

    with contextlib.suppress(Exception):
        cli.main(shop.arguments("backup-run", "--execute", order=path))

    assert removed == ([] if ended else ["x"])
    assert [facts["order_not_after"] for facts in recorded] == [end]


def test_a_deploy_does_not_take_a_backup_order_nor_a_backup_a_receipt(
    orders: Orders, shop, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    order = orders.signed()
    with pytest.raises(PreconditionFailed, match="Control V2"):
        cli._require_grant(
            SimpleNamespace(target="host", authorization=order),
            None,  # type: ignore[arg-type]
            "deploy",
            execution_plan=None,
        )
    receipt = tmp_path / "receipt.json"
    receipt.write_text('{"authorization_material": {}, "dispatch_material": {}}')
    said = _refused(shop, capsys, "backup-run", str(receipt))
    assert "backup order refused" in said


# ── the restore itself ─────────────────────────────────────────────────────


class Server:
    """Answers which database server this is."""

    def __init__(self, identifier: str) -> None:
        self.identifier = identifier
        self.asked: list[str] = []

    def query(self, server: object, sql: str, **_: object) -> str:
        self.asked.append(sql)
        assert "system_identifier" in sql, sql
        return f"{self.identifier}\n"


def _restore(tmp_path: Path, orders: Orders, docker: object, path: str, **more: Any):
    spec = tmp_path / "backup.toml"
    spec.write_text(SPEC)
    order = backup_order.load_order(
        path, kind="restore", product="shop", environment="test"
    )
    return dataset_rehearsal.restore(
        order=order,
        product="shop",
        environment="test",
        datasets=list(load_backup(spec).datasets),
        docker=docker,  # type: ignore[arg-type]
        secrets_dir=tmp_path / "secrets",
        root=more.pop("root", tmp_path / "runs"),
        **more,
    )


MANIFEST = {
    "engine": "postgres",
    "system_identifier": "111",
    "administrator": "postgres",
    "database": "shop",
    "app_key_ids": [],
    "holds": [],
    "sequence": 1,
    "created_at_epoch": 1,
}


@pytest.fixture
def one_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        dataset_backup,
        "manifests",
        lambda folder: [(folder / "primary_1.dmbackup.json", MANIFEST)],
    )
    monkeypatch.setattr(
        dataset_rehearsal, "_load", lambda path, now: (dict(MANIFEST), {})
    )


@pytest.mark.parametrize(
    ("server", "named", "words"),
    [
        ("333", "222", "not the server the order names"),
        # The source is refused even by an order that names it.
        ("111", "111", "was taken from"),
    ],
)
def test_the_restore_itself_checks_the_server(
    server: str,
    named: str,
    words: str,
    orders: Orders,
    one_run: None,
    tmp_path: Path,
) -> None:
    path = orders.signed("restore", server=named)
    with pytest.raises(PreconditionFailed) as refused:
        _restore(tmp_path, orders, Server(server), path)
    expected = dataset_rehearsal._CAME_FROM if server == "111" else words
    assert expected in str(refused.value)
    assert not (orders.spent / "test-1").exists()


@pytest.fixture
def restores(one_run: None, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A restore whose data goes in; setting the passwords then fails."""
    done: list[str] = []
    nothing = {
        "_check_roles": lambda *a, **k: frozenset(),
        "_lines": lambda *a, **k: ["shop"],
        "_apply": lambda *a, **k: done.append("data"),
        "_compare": lambda *a, **k: [],
        "_secret_problems": lambda *a, **k: [],
    }
    for name, value in nothing.items():
        monkeypatch.setattr(dataset_rehearsal, name, value)
    monkeypatch.setattr(
        dataset_rehearsal,
        "_check_target",
        lambda code, server, path, *a, **k: dataset_rehearsal._Target(
            code, server, dict(MANIFEST), {"globals": path}, path, False
        ),
    )

    def passwords(*a: object, **k: object) -> None:
        raise StepFailed("restore", "no passwords")

    monkeypatch.setattr(dataset_rehearsal, "_set_passwords", passwords)
    monkeypatch.setattr(dataset_rehearsal.gzip, "open", _empty_dump)
    return done


def _empty_dump(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
    return contextlib.nullcontext(iter(()))


def test_data_restored_without_passwords_spends_the_order_for_every_root(
    orders: Orders, restores: list[str], tmp_path: Path
) -> None:
    path = orders.signed("restore")
    with pytest.raises(StepFailed, match="no passwords"):
        _restore(tmp_path, orders, Server("222"), path)
    assert restores == ["data"]
    with pytest.raises(PreconditionFailed, match="spent"):
        _restore(tmp_path, orders, Server("222"), path, root=tmp_path / "other")


def test_a_restore_that_fails_before_its_data_is_in_leaves_the_order(
    orders: Orders,
    restores: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dataset_rehearsal, "_compare", lambda *a, **k: ["short"])
    path = orders.signed("restore")
    for _ in range(2):
        with pytest.raises(StepFailed, match="short"):
            _restore(tmp_path, orders, Server("222"), path)
    assert restores == ["data", "data"]


def test_a_record_that_cannot_be_written_refuses_before_any_change(
    orders: Orders, restores: list[str], tmp_path: Path
) -> None:
    orders.spent.write_text("a file where the folder should be")
    with pytest.raises(PreconditionFailed, match="cannot be written"):
        _restore(tmp_path, orders, Server("222"), orders.signed("restore"))
    assert restores == [] and not (tmp_path / "runs").exists()


def test_one_order_runs_one_restore_at_a_time(
    orders: Orders, restores: list[str], tmp_path: Path
) -> None:
    path = orders.signed("restore")
    order = backup_order.load_order(
        path, kind="restore", product="shop", environment="test"
    )
    with backup_order.claim_order(order):
        with pytest.raises(PreconditionFailed, match="in use"):
            _restore(tmp_path, orders, Server("222"), path)
    assert restores == []


def test_the_library_restore_refuses_what_the_order_does_not_cover(
    orders: Orders, restores: list[str], tmp_path: Path
) -> None:
    with pytest.raises(PreconditionFailed, match="order"):
        _restore(tmp_path, orders, Server("222"), orders.signed("restore"), run="other")
    assert restores == []


# ── the clock ──────────────────────────────────────────────────────────────


def _clock(monkeypatch: pytest.MonkeyPatch, far: float | None) -> None:
    class Far:
        def listing(self, log: object) -> tuple[float, dict[str, object]]:
            if far is None:
                raise StepFailed("offsite", "unreachable")
            return time.time() + far, {}

    monkeypatch.setattr(backup_offsite, "offsite_for", lambda *a, **k: Far())


def _with_second_place(shop: SimpleNamespace) -> None:
    shop.spec.write_text(
        SPEC.replace("retention_days = 7\n", 'retention_days = 7\noffsite = "FAR"\n')
    )


def test_a_restore_refuses_a_clock_far_from_the_second_places(
    orders: Orders,
    shop,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_second_place(shop)
    _clock(monkeypatch, 400)
    said = _refused(shop, capsys, "backup-restore", orders.signed("restore"))
    assert "clock" in said


def test_a_restore_says_the_time_and_window_when_it_cannot_compare(
    orders: Orders,
    shop,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_second_place(shop)
    _clock(monkeypatch, None)
    with pytest.raises(Reached):
        cli.main(
            shop.arguments(
                "backup-restore", "--execute", order=orders.signed("restore")
            )
        )
    said = capsys.readouterr().out
    assert "not compared" in said and "the order runs" in said


# ── the alarm ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("days", "problem", "left"),
    [(31.5, False, 31), (29.5, False, 29), (-0.5, True, -1)],
)
def test_health_says_how_long_the_order_has(
    days: float, problem: bool, left: int
) -> None:
    now = time.time()
    record = {
        "outcome": "ok",
        "step": "",
        "leftovers": 0,
        "free_bytes": 10,
        "wanted_bytes": 0,
        "order_not_after": int(now + days * DAY),
    }

    class Far:
        def survey(self, log: object):  # type: ignore[no-untyped-def]
            name = "1-a.attempt.json"
            return now, {name: {"received": now, "record": record}}, 10**9

    dataset = SimpleNamespace(code="primary", restore_proof_max_age_days=30)
    health = backup_health.assess(dataset, Far(), None)  # type: ignore[arg-type]
    assert health.order_days_left == left
    assert ("order-ended" in health.problems) is problem


def test_the_far_side_keeps_the_orders_end(tmp_path: Path) -> None:
    from dotmac_deployment_foundation import backup_receiver

    record = {
        "outcome": "ok",
        "step": "",
        "leftovers": 0,
        "free_bytes": 1,
        "wanted_bytes": 0,
        "order_not_after": 5,
        "something_else": 1,
    }
    path = tmp_path / "1-a.attempt.json"
    path.write_text(json.dumps(record))
    facts = backup_receiver._facts(path)
    assert facts is not None and facts["order_not_after"] == 5
    assert "something_else" not in facts


def test_the_alarm_rule_for_the_order_is_its_own(tmp_path: Path) -> None:
    text = backup_health.alert_rules(
        product="shop", environment="test", datasets=("primary",)
    )
    assert "dotmac_backup_order_days_left{" in text and "<= 30" in text
    backup_health.write_reports(
        [backup_health.DatasetHealth("primary", (), order_days_left=12)],
        product="shop",
        environment="test",
        status_file=tmp_path / "status.json",
        metrics_file=tmp_path / "backup.prom",
    )
    metrics = (tmp_path / "backup.prom").read_text()
    assert "dotmac_backup_order_days_left{" in metrics and "} 12" in metrics
    assert backup_health.backup_is_well(tmp_path / "status.json")


# ── the app's own keys ─────────────────────────────────────────────────────


@pytest.fixture
def keyed(restores: list[str], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A run of an app that encrypts with keys of its own."""
    monkeypatch.setitem(MANIFEST, "app_key_ids", ["ak-1"])
    monkeypatch.setattr(dataset_rehearsal, "_pause_outside_work", lambda *a: None)
    monkeypatch.setattr(dataset_rehearsal, "_set_passwords", lambda *a, **k: {})
    return restores


def _worker_keys(
    folder: Path, *ids: str, form: str = "dotmac-app-worker-keys/1"
) -> None:
    (folder / "worker").mkdir(exist_ok=True)
    document = {"format": form, "keys": [{"key_id": i} for i in ids]}
    (folder / "worker" / "worker.keys").write_text(json.dumps(document))


def _key_check(tmp_path: Path, *files: str) -> dataset_rehearsal.AppKeyCheck:
    folder = tmp_path / "keys"
    folder.mkdir(exist_ok=True)
    for name in files:
        (folder / name).write_text("made up")
    if files:
        _worker_keys(folder, *files)
    return dataset_rehearsal.AppKeyCheck(image="app:test", key_dir=folder)


@pytest.mark.parametrize("given", ["nothing", "an empty folder", "no folder"])
def test_without_the_app_keys_nothing_changes_and_the_order_is_kept(
    given: str, orders: Orders, keyed: list[str], tmp_path: Path
) -> None:
    check = None
    if given != "nothing":
        check = _key_check(tmp_path)
    if given == "no folder":
        check.key_dir.rmdir()  # type: ignore[union-attr]
    path = orders.signed("restore")
    with pytest.raises(PreconditionFailed, match="app keys.*--key-dir.*--data-only"):
        _restore(
            tmp_path,
            orders,
            Server("222"),
            path,
            app_image="app:test",
            key_check=check,
        )
    assert keyed == [] and not (orders.spent / "test-1").exists()


def test_data_only_is_said_openly_and_recorded(
    orders: Orders, keyed: list[str], tmp_path: Path
) -> None:
    done, remaining = _restore(
        tmp_path,
        orders,
        Server("222"),
        orders.signed("restore"),
        app_image="app:test",
        data_only=True,
    )
    assert keyed == ["data"] and done.runs
    record = tmp_path / "runs/test/shop/primary/primary_1.restore.json"
    assert json.loads(record.read_text())["data_only"] is True
    assert (orders.spent / "test-1").exists()


def test_data_only_and_the_keys_do_not_go_together(
    orders: Orders, keyed: list[str], tmp_path: Path
) -> None:
    with pytest.raises(PreconditionFailed, match="--data-only"):
        _restore(
            tmp_path,
            orders,
            Server("222"),
            orders.signed("restore"),
            app_image="app:test",
            key_check=_key_check(tmp_path, "ak-1"),
            data_only=True,
        )
    assert keyed == []


def test_keys_that_are_given_go_on_as_before(
    orders: Orders, keyed: list[str], tmp_path: Path
) -> None:
    _restore(
        tmp_path,
        orders,
        Server("222"),
        orders.signed("restore"),
        app_image="app:test",
        key_check=_key_check(tmp_path, "ak-1"),
    )
    record = tmp_path / "runs/test/shop/primary/primary_1.restore.json"
    assert keyed == ["data"] and "data_only" not in json.loads(record.read_text())


def test_the_command_hands_data_only_to_the_restore(
    orders: Orders, shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[object] = []

    def restore(**facts: object) -> None:
        given.append(facts["data_only"])
        raise Reached("restore")

    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(dataset_rehearsal, "server_identity", lambda *a: "222")
    monkeypatch.setattr(dataset_rehearsal, "restore", restore)
    for more in ((), ("--data-only",)):
        arguments = shop.arguments(
            "backup-restore", "--execute", *more, order=orders.signed("restore")
        )
        with pytest.raises(Reached):
            cli.main(arguments)
    assert given == [False, True]


@pytest.mark.parametrize("given", ["any file", "not json", "other form", "other key"])
def test_a_file_that_is_not_the_apps_key_file_is_no_key(
    given: str, orders: Orders, keyed: list[str], tmp_path: Path
) -> None:
    check = _key_check(tmp_path)
    (check.key_dir / "notes.txt").write_text("made up")
    if given == "not json":
        (check.key_dir / "worker").mkdir()
        (check.key_dir / "worker" / "worker.keys").write_text("made up")
    elif given == "other form":
        _worker_keys(check.key_dir, "ak-1", form="dotmac-app-web-keys/1")
    elif given == "other key":
        _worker_keys(check.key_dir, "ak-9")
    with pytest.raises(PreconditionFailed, match="app keys.*--key-dir.*--data-only"):
        _restore(
            tmp_path,
            orders,
            Server("222"),
            orders.signed("restore"),
            app_image="app:test",
            key_check=check,
        )
    assert keyed == []


# ── a second reader of the server, right before each dataset ──────────────

TWO = SPEC + (
    '[[backup.datasets]]\ncode = "second"\nkind = "postgres"\n'
    'retention_days = 7\n[backup.datasets.server]\ncontainer = "d"\n'
    'database = "shop"\nnot_empty = ["public.people"]\n'
)


def _two_datasets(
    tmp_path: Path,
    orders: Orders,
    monkeypatch: pytest.MonkeyPatch,
    *,
    change: str,
    during: str,
) -> tuple[list[str], str]:
    """Restore two datasets fetched from the second place; while `during` runs
    something happens to one server. Returns what was changed and the refusal."""
    servers = {"c": ["222", "0"], "d": ["222", "0"]}  # identifier, objects
    applied: list[str] = []

    def happen(container: str) -> None:
        if change == "swapped":
            servers[container][0] = "333"
        else:
            servers[container][1] = "5"

    def fetch(offsite: object, folder: Path, *a: object, **k: object):  # type: ignore[no-untyped-def]
        if during == "the second fetch" and folder.name == "second":
            happen("c")
        return folder / "primary_1.dmbackup.json", (), None

    def apply(
        manifest: object,
        files: object,
        docker: object,
        server: Any,
        *a: object,
        **k: object,
    ) -> None:
        applied.append(server.container)
        if during == "the first load" and server.container == "c":
            happen("d")

    class Two:
        def query(self, server: Any, sql: str, **_: object) -> str:
            return servers[server.container][1] + "\n"

    patched = {
        "_fetch_run": fetch,
        "_apply": apply,
        "_check_roles": lambda *a, **k: frozenset(),
        "_lines": lambda *a, **k: ["shop"],
        "_compare": lambda *a, **k: [],
        "_secret_problems": lambda *a, **k: [],
        "_set_passwords": lambda *a, **k: {},
        "server_identity": lambda server, *a, **k: servers[server.container][0],
    }
    for name, value in patched.items():
        monkeypatch.setattr(dataset_rehearsal, name, value)
    monkeypatch.setattr(dataset_rehearsal.gzip, "open", _empty_dump)
    monkeypatch.setattr(
        dataset_rehearsal,
        "_load",
        lambda path, now: (dict(MANIFEST), {"globals": path}),
    )
    spec = tmp_path / "two.toml"
    spec.write_text(TWO)
    path = orders.signed(
        "restore", runs={"primary": "primary_1", "second": "primary_1"}
    )
    said = ""
    try:
        dataset_rehearsal.restore(
            order=backup_order.load_order(
                path, kind="restore", product="shop", environment="test"
            ),
            product="shop",
            environment="test",
            datasets=list(load_backup(spec).datasets),
            docker=Two(),  # type: ignore[arg-type]
            secrets_dir=tmp_path / "secrets",
            root=tmp_path / "runs",
            offsites={"primary": None, "second": None},  # type: ignore[dict-item]
        )
    except PreconditionFailed as error:
        said = str(error)
        assert not list(orders.spent.glob("[!.]*"))
    return applied, said


@pytest.mark.parametrize(
    ("change", "words"),
    [("swapped", "not the server the order names"), ("filled", "not empty")],
)
@pytest.mark.parametrize(
    ("during", "changed"),
    [("the second fetch", []), ("the first load", ["c"])],
)
def test_each_server_is_checked_again_right_before_it_is_changed(
    change: str,
    words: str,
    during: str,
    changed: list[str],
    orders: Orders,
    one_run: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    applied, said = _two_datasets(
        tmp_path, orders, monkeypatch, change=change, during=during
    )
    assert words in said and applied == changed


def test_two_datasets_that_stay_as_they_were_are_restored(
    orders: Orders, one_run: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    applied, said = _two_datasets(
        tmp_path, orders, monkeypatch, change="swapped", during="nothing"
    )
    assert applied == ["c", "d"] and said == ""


# ── the record of spent orders ────────────────────────────────────────────


def test_an_order_that_cannot_be_marked_spent_is_in_doubt_and_not_used_again(
    orders: Orders,
    restores: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = os.open

    def full(path: Any, *args: Any, **kwargs: Any) -> int:
        if Path(path) == orders.spent / "test-1":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(backup_order.os, "open", full)
    path = orders.signed("restore")
    with pytest.raises(StepFailed, match="data is in.*in doubt"):
        _restore(tmp_path, orders, Server("222"), path)
    monkeypatch.setattr(backup_order.os, "open", real)
    with pytest.raises(PreconditionFailed, match="in doubt"):
        _restore(tmp_path, orders, Server("222"), path)
    assert restores == ["data"]


def test_a_restore_killed_in_its_last_load_leaves_the_order_in_doubt(
    orders: Orders,
    restores: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(
        dataset_rehearsal,
        "_apply",
        lambda *a, **k: seen.append((orders.spent / "test-1.doubt").exists()),
    )
    with pytest.raises(StepFailed, match="no passwords"):
        _restore(tmp_path, orders, Server("222"), orders.signed("restore"))
    # Written before the load, gone once the order is marked spent.
    assert seen == [True]
    assert not (orders.spent / "test-1.doubt").exists()


@pytest.mark.parametrize("fields", [3, 4])
def test_a_second_key_on_a_revoked_line_refuses(
    fields: int, orders: Orders, shop, capsys: pytest.CaptureFixture[str]
) -> None:
    other = new_key(orders.folder / "keys", "other")
    line = f"{other.public} {orders.key.public}".split()[:fields]
    (orders.trust / "revoked_keys").write_text(" ".join(line) + "\n")
    said = _refused(shop, capsys, "backup-run", orders.signed())
    assert "revoked_keys is damaged" in said


# ── an ended order removes nothing, by any road ────────────────────────────


def _run_on_disk(folder: Path, number: int, *, days_old: int) -> str:
    """A complete local run, as a capture leaves it."""
    stem = f"primary_2020010{number}_000000"
    artifacts = []
    for role, suffix in (
        ("globals", ".globals.sql.gz"),
        ("dump", ".dump"),
        ("catalogue", ".catalogue.gz"),
    ):
        data = f"{stem} {role}".encode()
        if suffix.endswith(".gz"):
            data = gzip.compress(data, mtime=0)
        (folder / f"{stem}{suffix}").write_bytes(data)
        artifacts.append(
            {
                "role": role,
                "file": f"{stem}{suffix}",
                "bytes": len(data),
                "digest": hashlib.sha256(data).hexdigest(),
            }
        )
    manifest = {
        "schema": dataset_backup.SCHEMA,
        "engine": "postgres",
        "created_at_epoch": int(time.time()) - days_old * DAY,
        "sequence": number,
        "holds": [],
        "system_identifier": "1",
        "checksum": "sha256",
        "artifacts": artifacts,
    }
    name = f"{stem}{dataset_backup.MANIFEST_SUFFIX}"
    (folder / name).write_text(json.dumps(manifest))
    return stem


def _dataset(tmp_path: Path):  # type: ignore[no-untyped-def]
    spec = tmp_path / "keep.toml"
    spec.write_text(
        SPEC.replace("retention_days = 7\n", "retention_days = 7\nkeep_last = 1\n")
    )
    return load_backup(spec).dataset("primary")


def _files_in(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.name != ".lock"}


def _new_folder(tmp_path: Path) -> Path:
    folder = dataset_backup.dataset_folder(tmp_path / "kept", "test", "shop", "primary")
    dataset_backup._private_folders(folder)
    return folder


def _two_old_runs(tmp_path: Path) -> Path:
    folder = _new_folder(tmp_path)
    _run_on_disk(folder, 1, days_old=30)
    _run_on_disk(folder, 2, days_old=20)
    return folder


def _clean(folder: Path, tmp_path: Path, **more: Any) -> list[str]:
    return backup_offsite.apply_retention(
        folder, _dataset(tmp_path), needs_offsite=False, **more
    )


@pytest.mark.parametrize(
    "record", [b'{"order_not_after": 1000}', b"", b"not json", b"[1]"]
)
def test_the_clean_up_of_a_deploy_removes_nothing_once_the_order_ended(
    record: bytes, tmp_path: Path
) -> None:
    folder = _two_old_runs(tmp_path)
    (folder / "last.attempt.json").write_bytes(record)
    before = _files_in(folder)
    assert _clean(folder, tmp_path) == []
    assert _files_in(folder) == before


@pytest.mark.parametrize("record", [None, {}, {"order_not_after": 2**40}])
def test_the_clean_up_goes_on_where_no_order_has_ended(
    record: dict[str, int] | None, tmp_path: Path
) -> None:
    folder = _two_old_runs(tmp_path)
    if record is not None:
        (folder / "last.attempt.json").write_text(json.dumps(record))
    assert _clean(folder, tmp_path) == ["primary_20200101_000000"]


def test_a_new_order_starts_the_clean_up_again_in_its_first_run(
    tmp_path: Path,
) -> None:
    folder = _two_old_runs(tmp_path)
    (folder / "last.attempt.json").write_text('{"order_not_after": 1000}')
    assert _clean(folder, tmp_path, order_not_after=2**40) == [
        "primary_20200101_000000"
    ]


def test_an_order_that_ends_during_a_long_run_removes_nothing(tmp_path: Path) -> None:
    folder = _two_old_runs(tmp_path)
    assert _clean(folder, tmp_path, order_not_after=int(time.time()) - 1) == []


@pytest.mark.parametrize(("end", "ended"), [(-60, True), (90 * DAY, False)])
def test_the_attempt_record_says_it_ran_on_an_ended_order(
    end: int, ended: bool, tmp_path: Path
) -> None:
    folder = _new_folder(tmp_path)
    _run_on_disk(folder, 1, days_old=0)
    backup_health.report_attempt(
        folder,
        None,
        outcome="ok",
        order_not_after=int(time.time()) + end,
        reserve_bytes=1000,
    )
    record = json.loads((folder / "last.attempt.json").read_text())
    assert record.get("order_ended", False) is ended
    # The space alarm comes before the backup refuses for want of room.
    size = sum(
        len(data)
        for name, data in _files_in(folder).items()
        if name.endswith((".gz", ".dump"))
    )
    assert record["wanted_bytes"] == 1000 + 3 * size


def test_a_record_that_cannot_be_written_keeps_the_one_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _new_folder(tmp_path)
    (folder / "last.attempt.json").write_text('{"order_not_after": 1000}')

    def full(path: Path):  # type: ignore[no-untyped-def]
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(dataset_backup, "_private_file", full)
    backup_health.report_attempt(folder, None, outcome="ok", order_not_after=2**40)
    assert (folder / "last.attempt.json").read_text() == '{"order_not_after": 1000}'


def test_health_names_an_ended_order_where_there_is_no_second_place(
    orders: Orders, shop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_offsite, "offsite_for", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(cli, "_clear_rehearsals", lambda docker, folder: 0)
    folder = dataset_backup.dataset_folder(shop.root, "test", "shop", "primary")
    folder.mkdir(parents=True)
    (folder / "last.attempt.json").write_text('{"order_not_after": 1000}')
    status = tmp_path / "status.json"
    cli.main(
        [
            "-f", str(tmp_path / "backup.toml"), "backup-health",
            "--environment", "test", "--root", str(shop.root),
            "--status-file", str(status),
        ]
    )  # fmt: skip
    assert "order-ended" in status.read_text()


def test_a_full_disk_leaves_the_backups_already_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = _dataset(tmp_path)
    folder = _new_folder(tmp_path)
    _run_on_disk(folder, 1, days_old=30)
    _run_on_disk(folder, 2, days_old=20)
    before = _files_in(folder)
    cleaned: list[str] = []

    def fill(*, folder: Path, stem: str, artifacts: list[Any], **_: Any) -> None:
        with dataset_backup._artifact(
            folder, f"{stem}.dump", "dump", artifacts, "sha256", compress=False
        ) as write:
            write(b"half a dump")
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(dataset_backup, "_image", lambda *a: {})
    monkeypatch.setattr(dataset_backup, "_capture_postgres", fill)
    with pytest.raises(StepFailed, match="No space left on device"):
        dataset_backup.run_backup(
            product="shop",
            environment="test",
            dataset=dataset,
            server=dataset.server,
            docker=None,  # type: ignore[arg-type]
            root=tmp_path / "kept",
            after=lambda run: cleaned.append("x"),
        )
    left = _files_in(folder)
    assert {name: left[name] for name in before} == before
    extra = {name.rsplit(".", 1)[1] for name in set(left) - set(before)}
    assert extra <= {"log", "FAILED"} and cleaned == []


# ── a clock turned back into the order's period ───────────────────────────


@pytest.mark.parametrize("road", ["clean-up", "deploy"])
def test_a_clock_turned_back_does_not_start_the_clean_up_again(
    road: str, tmp_path: Path
) -> None:
    folder = _two_old_runs(tmp_path)
    end = int(time.time()) - 5 * DAY
    # The first night, after the end: a run is taken and nothing is removed.
    _run_on_disk(folder, 3, days_old=4)
    assert _clean(folder, tmp_path, order_not_after=end) == []
    # The second night, with the clock set back into the order's period.
    _run_on_disk(folder, 4, days_old=10)
    before = _files_in(folder)
    back = end - DAY
    more: dict[str, Any] = {"clock": lambda: back}
    if road == "clean-up":
        more["order_not_after"] = end
    else:
        (folder / "last.attempt.json").write_text(json.dumps({"order_not_after": end}))
        before = _files_in(folder)
    assert _clean(folder, tmp_path, **more) == []
    assert _files_in(folder) == before


def test_health_and_the_record_say_ended_with_the_clock_turned_back(
    tmp_path: Path,
) -> None:
    folder = _new_folder(tmp_path)
    end = int(time.time()) - 5 * DAY
    _run_on_disk(folder, 1, days_old=4)
    backup_health.report_attempt(
        folder, None, outcome="ok", order_not_after=end, clock=lambda: end - DAY
    )
    assert json.loads((folder / "last.attempt.json").read_text())["order_ended"] is True
    assert backup_health.order_ended(folder, clock=lambda: end - DAY)


# ── the space alarm: several nights ahead, for all that share the room ─────

GB = 1024**3


def _nights_left(sizes: list[int], reserve: int, side: str) -> int:
    """Fill a shared disk (or the product's limit) night by night, without any
    clean-up; how many whole good nights follow the first space alarm."""
    free = reserve + 40 * sum(sizes)
    alarmed, good = False, 0
    for _ in range(80):
        night_good = True
        for size in sizes:
            needed = reserve + 2 * size if side == "source" else size
            if free < needed:
                night_good = False
            else:
                free -= size
        if alarmed:
            if not night_good:
                return good
            good += 1
        found = backup_health.with_space(
            [
                backup_health.DatasetHealth(
                    f"d{number}",
                    (),
                    newest_bytes=size,
                    reserve_bytes=reserve,
                    source_free_bytes=free if side == "source" else None,
                    far_free_bytes=free if side == "far" else None,
                )
                for number, size in enumerate(sizes)
            ],
            warn_nights=7,
        )
        low = [f"{side}-space-low" in r.problems for r in found]
        assert len(set(low)) == 1, "they share the room, so all say it or none"
        alarmed = alarmed or low[0]
    raise AssertionError("the disk never filled")


@pytest.mark.parametrize("side", ["source", "far"])
@pytest.mark.parametrize(
    "sizes",
    [[GB], [GB, GB], [GB] * 4, [8 * GB, GB // 8]],
    ids=["one", "two", "four", "unequal"],
)
def test_the_space_alarm_leaves_the_nights_it_promises(
    sizes: list[int], side: str
) -> None:
    left = _nights_left(sizes, GB if side == "source" else 0, side)
    assert 7 <= left <= 10


def test_each_problem_has_its_own_figure_and_alarm(tmp_path: Path) -> None:
    result = backup_health.DatasetHealth(
        "primary", ("order-ended", "source-space-low", 'held:odd"name')
    )
    backup_health.write_reports(
        [result],
        product="shop",
        environment="test",
        status_file=tmp_path / "status.json",
        metrics_file=tmp_path / "backup.prom",
    )
    metrics = (tmp_path / "backup.prom").read_text()
    of = 'product="shop",environment="test",dataset="primary"'
    for problem in ("order-ended", "source-space-low", 'held:odd\\"name'):
        assert f'dotmac_backup_problem{{{of},problem="{problem}"}} 1' in metrics
    text = backup_health.alert_rules(
        product="shop", environment="test", datasets=["primary"]
    )
    assert "DotmacBackupProblem" in text and "dotmac_backup_problem{" in text


def test_health_checks_the_local_space_without_a_second_place(
    shop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup_offsite, "offsite_for", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_backup_docker", lambda args: None)
    monkeypatch.setattr(cli, "_clear_rehearsals", lambda docker, folder: 0)
    folder = dataset_backup.dataset_folder(shop.root, "test", "shop", "primary")
    dataset_backup._private_folders(folder)
    _run_on_disk(folder, 1, days_old=0)
    monkeypatch.setattr(
        backup_health.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=100, used=99, free=1),
    )
    status = tmp_path / "status.json"
    cli.main(
        [
            "-f", str(tmp_path / "backup.toml"), "backup-health",
            "--environment", "test", "--root", str(shop.root),
            "--status-file", str(status),
        ]
    )  # fmt: skip
    problems = json.loads(status.read_text())["datasets"]["primary"]
    assert "source-space-low" in problems and "no-second-place" in problems


# ── a run dated ahead of the clock is named ───────────────────────────────

AHEAD = "run-dated-ahead:primary_20200103_000000"


def test_health_names_the_run_dated_ahead_that_stops_the_clean_up(
    tmp_path: Path,
) -> None:
    folder = _two_old_runs(tmp_path)
    assert not _named_ahead(backup_health.local_health("primary", folder))
    _run_on_disk(folder, 3, days_old=-400)
    _run_on_disk(folder, 4, days_old=0)
    before = _files_in(folder)
    assert _clean(folder, tmp_path, order_not_after=int(time.time()) + 30 * DAY) == []
    assert _files_in(folder) == before
    assert _named_ahead(backup_health.local_health("primary", folder)) == [AHEAD]


@pytest.mark.parametrize("held", ["second place", "here only"])
def test_health_names_a_run_dated_ahead_beside_a_second_place(
    held: str, tmp_path: Path
) -> None:
    now = time.time()
    folder = _new_folder(tmp_path)
    files: dict[str, Any] = {}

    def far_run(number: int, made: float) -> None:
        files[f"primary_2020010{number}_000000{dataset_backup.MANIFEST_SUFFIX}"] = {
            "received": made if made < now else now - DAY,
            "record": {
                "created_at_epoch": made,
                "artifacts": [{"role": "dump", "file": "x", "bytes": 1}],
                "holds": [],
            },
        }

    far_run(4, now)  # the newest is dated rightly
    if held == "second place":
        far_run(3, now + 400 * DAY)
    else:
        _run_on_disk(folder, 3, days_old=-400)

    class Far:
        def survey(self, log: object):  # type: ignore[no-untyped-def]
            return now, files, 10**9

    dataset = SimpleNamespace(
        code="primary",
        restore_proof_max_age_days=30,
        expected_backup_interval_seconds=DAY,
        server=None,
    )
    health = backup_health.assess(dataset, Far(), None, folder=folder)  # type: ignore[arg-type]
    assert _named_ahead(health) == [AHEAD]


def _named_ahead(health: backup_health.DatasetHealth) -> list[str]:
    return [p for p in health.problems if p.startswith("run-dated-ahead")]


# ── a full disk and the record of spent orders ────────────────────────────


def test_a_full_disk_before_the_first_change_leaves_the_order_unused(
    orders: Orders,
    restores: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def full(record: Path) -> None:
        record.write_bytes(b"")  # named, and then no room for its content
        raise OSError(errno.ENOSPC, "No space left on device")

    real = backup_order._record
    monkeypatch.setattr(backup_order, "_record", full)
    path = orders.signed("restore")
    with pytest.raises(PreconditionFailed, match="cannot be written"):
        _restore(tmp_path, orders, Server("222"), path)
    monkeypatch.setattr(backup_order, "_record", real)
    assert restores == [] and not [
        p.name for p in orders.spent.iterdir() if not p.name.endswith(".lock")
    ]
    with pytest.raises(StepFailed, match="no passwords"):
        _restore(tmp_path, orders, Server("222"), path)
    assert restores == ["data"]


def test_the_doubt_record_needs_no_new_room_at_the_last_load(
    orders: Orders,
    restores: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The disk fills while the data goes in: the order is still marked."""

    def full(*args: object) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(
        dataset_rehearsal,
        "_check_target",
        lambda code, server, path, *a, **k: (
            monkeypatch.setattr(backup_order.os, "write", full)
            or dataset_rehearsal._Target(
                code, server, dict(MANIFEST), {"globals": path}, path, False
            )
        ),
    )
    path = orders.signed("restore")
    with pytest.raises(StepFailed, match="in doubt"):
        _restore(tmp_path, orders, Server("222"), path)
    assert restores == ["data"] and (orders.spent / "test-1.doubt").exists()
