"""What only real servers can prove about the order and a restore: a server
swapped or filled between the checks and the load, a restore killed half way,
the app's own key check with throwaway keys, and a disk that is really full.

Containers and file systems are made here and removed; all data and keys are
made up.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy
from dotmac_deployment_foundation import (
    backup_order,
    backup_receiver,
    cli,
    dataset_rehearsal,
)
from dotmac_deployment_foundation.dataset_backup import (
    Docker,
    manifests,
    run_backup,
    verify_run,
)
from dotmac_deployment_foundation.errors import PreconditionFailed

from tests.unit import foundation_backup_age as ages
from tests.unit.foundation_backup_orders import Signing
from tests.unit.test_foundation_backup_mongo_docker import MISSING as NO_MONGO
from tests.unit.test_foundation_backup_mongo_docker import Acs, acs  # noqa: F401
from tests.unit.test_foundation_backup_rehearsal_docker import _dataset
from tests.unit.test_foundation_backup_review_docker import Shop, shop  # noqa: F401
from tests.unit.test_foundation_dataset_backup_docker import (
    DOCKER,
    IMAGE,
    REQUIRED,
    _docker,
    _psql,
    _start,
    _usable,
)

pytestmark = [
    pytest.mark.skipif(
        not REQUIRED and not _usable(),
        reason=f"run docker_images/run.sh: needs {IMAGE}",
    ),
    pytest.mark.usefixtures("signing"),
]

PEOPLE = (
    "CREATE DATABASE shop;\n\\c shop\n"
    "CREATE TABLE public.people (id int PRIMARY KEY);\n"
    "INSERT INTO public.people SELECT generate_series(1, 30);\n"
)


def _take(tmp_path: Path, container: str, extra: str = "") -> None:
    dataset = _dataset(tmp_path, container, extra)
    run_backup(
        product="shop",
        environment="test",
        dataset=dataset,
        server=dataset.server,
        docker=Docker(DOCKER),
        root=tmp_path / "runs",
        reserve_bytes=1024 * 1024,
    )


def _restore(  # type: ignore[no-untyped-def]
    tmp_path: Path,
    container: str,
    signing: Signing,
    *,
    extra: str = "",
    secrets: str = "secrets",
    order: Any = None,
    **options: Any,
):
    """Under a fresh order for this server, or under the one given."""
    dataset = _dataset(tmp_path, container, extra)
    order = order or signing.restore_order(
        [dataset],
        product="shop",
        environment="test",
        root=tmp_path / "runs",
        docker=Docker(DOCKER),
    )
    return dataset_rehearsal.restore(
        order=order,
        product="shop",
        environment="test",
        datasets=[dataset],
        docker=Docker(DOCKER),
        secrets_dir=tmp_path / secrets,
        root=tmp_path / "runs",
        **options,
    )


def _value(container: str, sql: str, database: str = "shop") -> str:
    done = _docker(
        "exec", container, "psql", "-U", "postgres", "-d", database, "-Atc", sql
    )
    return done.stdout.strip() if done.returncode == 0 else "no database"


@pytest.fixture
def servers() -> Iterator[tuple[str, str]]:
    """A source holding made-up people, and an empty new server."""
    names = tuple(f"dmbk-test-proof-{uuid.uuid4().hex[:8]}" for _ in range(2))
    try:
        for name in names:
            _start(name)
        _psql(names[0], PEOPLE)
        yield names[0], names[1]
    finally:
        for name in names:
            _docker("rm", "-f", "-v", name)


def _after_the_first_check(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]
) -> None:
    """Something happens to the server between its first check and the load."""
    real = dataset_rehearsal._check_target
    seen: list[int] = []

    def checked(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        found = real(*args, **kwargs)
        if not seen:
            seen.append(1)
            change()
        return found

    monkeypatch.setattr(dataset_rehearsal, "_check_target", checked)


def test_a_server_swapped_after_its_check_is_not_loaded(
    servers: tuple[str, str],
    tmp_path: Path,
    signing: Signing,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, new = servers
    _take(tmp_path, source)

    def swap() -> None:
        _docker("rm", "-f", "-v", new)
        _start(new)  # the same name, another database server

    _after_the_first_check(monkeypatch, swap)
    with pytest.raises(PreconditionFailed, match="not the server the order names"):
        _restore(tmp_path, new, signing)
    assert _value(new, "SELECT 1") == "no database"
    assert not list(signing.orders.spent.glob("[!.]*"))


def test_a_database_filled_after_its_check_is_not_dropped(
    servers: tuple[str, str],
    tmp_path: Path,
    signing: Signing,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, new = servers
    _take(tmp_path, source)

    def fill() -> None:
        _psql(
            new,
            "CREATE DATABASE shop;\n\\c shop\nCREATE TABLE public.theirs (x int);\n"
            "INSERT INTO public.theirs VALUES (7);\n",
        )

    _after_the_first_check(monkeypatch, fill)
    with pytest.raises(PreconditionFailed, match="not empty"):
        _restore(tmp_path, new, signing)
    assert _value(new, "SELECT x FROM public.theirs") == "7"
    assert _value(new, "SELECT to_regclass('public.people')") == ""


_CHILD = """
import json, sys
from pathlib import Path
from dotmac_deployment_foundation import backup_order, dataset_rehearsal
from dotmac_deployment_foundation.dataset_backup import Docker
from dotmac_deployment_foundation.spec import load_backup

given = json.loads(sys.argv[1])
backup_order.TRUST_DIR = Path(given["trust"])
backup_order.SPENT_DIR = Path(given["spent"])
backup_order.TRUSTED_UID = given["uid"]
backup_order.SSH_KEYGEN = given["keygen"]
order = backup_order.load_order(
    given["order"], kind="restore", product="shop", environment="test"
)
dataset_rehearsal.restore(
    order=order,
    product="shop",
    environment="test",
    datasets=list(load_backup(given["spec"]).datasets),
    docker=Docker(given["docker"]),
    secrets_dir=Path(given["secrets"]),
    root=Path(given["root"]),
)
"""


def test_a_restore_killed_half_way_leaves_the_order_in_doubt(
    servers: tuple[str, str],
    tmp_path: Path,
    signing: Signing,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, new = servers
    _psql(
        source,
        "\\c shop\nCREATE TABLE public.big AS SELECT g AS id, repeat(md5(g::text), 8) "
        "AS body FROM generate_series(1, 1500000) g;\n"
        "CREATE INDEX ON public.big (body);\n",
    )
    _take(tmp_path, source)
    # The order names the server it goes onto, and the child reads this file.
    signed = signing.restore_order(
        [_dataset(tmp_path, new)],
        product="shop",
        environment="test",
        root=tmp_path / "runs",
        docker=Docker(DOCKER),
    )
    orders = signing.orders
    order_file = max(orders.folder.glob("order-*.json"), key=os.path.getmtime)
    given = {
        "trust": str(orders.trust),
        "spent": str(orders.spent),
        "uid": os.getuid(),
        "keygen": backup_order.SSH_KEYGEN,
        "order": str(order_file),
        "spec": str(tmp_path / "backup.toml"),
        "docker": DOCKER,
        "secrets": str(tmp_path / "secrets"),
        "root": str(tmp_path / "runs"),
    }
    child = subprocess.Popen(  # noqa: S603  # nosec B603
        [sys.executable, "-c", _CHILD, json.dumps(given)],
        start_new_session=True,
    )
    loading = (
        "SELECT count(*) FROM pg_stat_activity WHERE query LIKE 'COPY public.big%'"
    )
    deadline = time.monotonic() + 180
    while _value(new, loading, "postgres") in {"0", "no database"}:
        assert child.poll() is None, "the restore ended before it could be killed"
        assert time.monotonic() < deadline, "the load was not seen"
        time.sleep(0.1)
    os.killpg(child.pid, signal.SIGKILL)
    child.wait(timeout=30)

    # What still runs inside the server, said in the test's output.
    with capsys.disabled():
        print("\nright after the kill:", _docker("top", new, "-eo", "pid,args").stdout)
    assert (orders.spent / f"{signed.order_id}.doubt").exists()
    assert not (orders.spent / signed.order_id).exists()
    working = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = 'shop' "
        "AND state <> 'idle' AND pid <> pg_backend_pid()"
    )
    deadline = time.monotonic() + 180
    while _value(new, working, "postgres") != "0":
        assert time.monotonic() < deadline, "work went on inside the server"
        time.sleep(1)
    with capsys.disabled():
        print("rows afterwards:", _value(new, "SELECT count(*) FROM public.big"))
    # Neither the same order nor a new one loads on top of what is there.
    with pytest.raises(PreconditionFailed, match="in doubt"):
        _restore(tmp_path, new, signing, secrets="secrets2", order=signed)
    with pytest.raises(PreconditionFailed, match="not empty"):
        _restore(tmp_path, new, signing, secrets="secrets3")


@pytest.mark.skipif(bool(NO_MONGO), reason=f"run docker_images/run.sh: {NO_MONGO}")
def test_mongodb_is_checked_again_right_before_the_load(
    acs: Acs,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert acs.run("backup-run", "--reserve-mb", "0") == 0
    acs.start(acs.fresh)
    acs.spec.write_text(acs.spec.read_text().replace(acs.name, acs.fresh))
    theirs = 'db.getSiblingDB("theirs").kept.insert({x: 7});'
    _after_the_first_check(monkeypatch, lambda: acs.js(theirs, name=acs.fresh))
    capsys.readouterr()

    assert acs.run("backup-restore", "--secrets-dir", str(acs.tmp / "s")) != 0
    assert "only onto a new one" in "".join(capsys.readouterr())
    said = acs.js(
        'print(db.getSiblingDB("theirs").kept.countDocuments({}) + " " + '
        'db.getSiblingDB("genieacs").devices.countDocuments({}));',
        name=acs.fresh,
    )
    assert said.split()[-2:] == ["1", "0"]


# ── the app's own key check, with the kernel's real tool ──────────────────

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


@pytest.fixture
def key_image(tmp_path: Path) -> Iterator[str]:
    """`dotmac-app-key` in a container: Python, the kernel from this tree and
    the libraries this test run itself uses."""
    name = f"dmbk-test-keytool-{uuid.uuid4().hex[:8]}"
    base = "python:3.12-slim"
    if _docker("image", "inspect", base).returncode:
        pytest.skip(f"run docker_images/run.sh: needs {base}")
    libraries = Path(sqlalchemy.__file__).resolve().parent.parent
    script = tmp_path / "dotmac-app-key"
    script.write_text(
        "#!/usr/local/bin/python\n"
        "from dotmac_kernel.app_keys import main\n"
        "raise SystemExit(main())\n"
    )
    script.chmod(0o755)
    try:
        _docker("create", "--name", name, base)
        for source, target in (
            (f"{libraries}/.", "/site"),
            (
                str(PACKAGES / "dotmac-kernel/src/dotmac_kernel"),
                "/kernel/dotmac_kernel",
            ),
            (str(script), "/usr/local/bin/dotmac-app-key"),
        ):
            if target.startswith("/kernel"):
                (tmp_path / "kernel").mkdir()
                _docker("cp", str(tmp_path / "kernel"), f"{name}:/kernel")
            done = _docker("cp", source, f"{name}:{target}")
            assert done.returncode == 0, done.stderr
        done = _docker(
            "commit",
            "--change", "ENV PYTHONPATH=/kernel:/site",
            "--change", "ENV DOTMAC_APP_NAME=shop",
            name, f"{name}:local",
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        yield f"{name}:local"
    finally:
        _docker("rm", "-f", "-v", name)
        _docker("rmi", f"{name}:local")


def _key_tool(image: str, server: str, keys: Path, *command: str) -> str:
    done = _docker(
        "run", "--rm", "--network", f"container:{server}",
        "-v", f"{keys}:/keys",
        "-e", "DOTMAC_APP_KEY_DIR=/keys",
        "-e", "MIGRATION_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1/shop",
        image, *command,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.parametrize("given", ["the right keys", "other keys"])
def test_the_apps_key_check_judges_the_restored_copy(
    given: str,
    servers: tuple[str, str],
    key_image: str,
    tmp_path: Path,
    signing: Signing,
) -> None:
    source, new = servers
    keys, others = tmp_path / "keys", tmp_path / "other-keys"
    keys.mkdir()
    others.mkdir()
    make = (
        "python",
        "-c",
        "from sqlalchemy import create_engine; import os; "
        "from dotmac_kernel.app_keys import key_checks; "
        "key_checks.create(create_engine(os.environ['MIGRATION_DATABASE_URL']), "
        "checkfirst=True)",
    )
    _key_tool(key_image, source, keys, *make)
    _key_tool(key_image, source, keys, "dotmac-app-key", "create")
    key_id = _value(source, "SELECT key_id FROM public.app_key_checks")
    _psql(
        source,
        "\\c shop\nCREATE TABLE public.settings (value_text text);\n"
        f"INSERT INTO public.settings VALUES ('enc:{key_id}:madeup');\n",
    )
    spec_extra = 'encrypted_columns = ["public.settings.value_text"]\n'
    _take(tmp_path, source, spec_extra)
    # The same files and ids with another private half; rights are kept.
    shutil.copytree(keys, others, dirs_exist_ok=True)
    target = others / "worker" / "worker.keys"
    changed = json.loads(target.read_text())
    for entry in changed["keys"]:
        entry["outside_private"] = "A" * 43 + "="
    target.write_text(json.dumps(changed))

    check = dataset_rehearsal.AppKeyCheck(
        image=key_image, key_dir=keys if given == "the right keys" else others
    )
    _, remaining = _restore(
        tmp_path, new, signing, extra=spec_extra, app_image=key_image, key_check=check
    )

    said = " ".join(remaining)
    if given == "the right keys":
        assert said == ""
    else:
        assert "do not show they open it" in said
    # The restored app is paused, by the real tool.
    assert _value(new, "SELECT database_mark FROM public.app_key_checks").startswith(
        "paused:"
    )


# ── a disk that is really full ────────────────────────────────────────────


@pytest.fixture
def small_disk(tmp_path: Path) -> Iterator[Callable[[str], Path]]:
    if os.getuid() != 0 or sys.platform != "linux":
        pytest.skip("making a small file system needs root on Linux")
    mounted: list[Path] = []

    def make(name: str) -> Path:
        folder = tmp_path / name
        folder.mkdir()
        subprocess.run(  # noqa: S603  # nosec B603 B607
            ["mount", "-t", "tmpfs", "-o", "size=24m", "tmpfs", str(folder)],  # noqa: S607
            check=True,
        )
        mounted.append(folder)
        return folder

    try:
        yield make
    finally:
        for folder in mounted:
            subprocess.run(  # noqa: S603  # nosec B603 B607
                ["umount", str(folder)],  # noqa: S607
                check=False,
            )


def _fill(folder: Path) -> None:
    with (folder / "filler").open("wb", buffering=0) as handle:
        try:
            while True:
                handle.write(b"\0" * 4096)
        except OSError:
            return


def _copy_of(folder: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file()
        and p.suffix in {".dump", ".gz", ".json", ".age"}
        and "attempt" not in p.name
    }


def test_a_full_source_disk_leaves_the_old_backups(
    shop: Shop,  # noqa: F811
    small_disk: Callable[[str], Path],
) -> None:
    root = small_disk("source")
    run = shop.arguments("backup-run", "--reserve-mb", "0")
    run[run.index("--root") + 1] = str(root)
    assert cli.main(run) == 0
    folder = root / "test" / shop.product / "primary"
    before = _copy_of(folder)
    _fill(root)
    time.sleep(1.1)

    assert cli.main(run) != 0

    assert {k: v for k, v in _copy_of(folder).items() if k in before} == before
    [(path, _)] = manifests(folder)
    assert verify_run(path) == []


def test_a_full_second_place_keeps_what_it_holds(
    shop: Shop,  # noqa: F811
    small_disk: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not ages.available():
        pytest.skip(f"run docker_images/run.sh: needs {ages.IMAGE}")
    age = ages.tools()
    monkeypatch.setattr("dotmac_deployment_foundation.backup_age.AGE_BIN", age.age)
    far = small_disk("far")
    login = " ".join(
        (sys.executable, "-I", backup_receiver.__file__, "serve", str(far),
         f"test/{shop.product}")
    )  # fmt: skip
    monkeypatch.setenv("FAR", login)
    spec = shop.tmp / "backup.toml"
    spec.write_text(
        spec.read_text().replace(
            "keep_last = 3\n", f'keep_last = 3\noffsite = "FAR"\n{age.setting}'
        )
    )
    assert shop.run() == 0
    before = _copy_of(far)
    assert before
    _fill(far)

    assert shop.run() != 0

    assert {k: v for k, v in _copy_of(far).items() if k in before} == before
    assert not list(far.rglob(".part-*"))
    # The new run is still here, to be sent when there is room again.
    assert len(manifests(shop.folder)) == 2
