"""The `[backup]` table: read on its own, and invisible to descriptors without
the new fields."""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_deployment_foundation import cli
from dotmac_deployment_foundation.errors import SpecError, UnknownFieldError
from dotmac_deployment_foundation.spec import ProductDeploymentSpec, load_backup

ROOT = Path(__file__).resolve().parents[2]

DATASET = """
[[backup.datasets]]
code = "primary"
kind = "postgres"
retention_days = 7
keep_last = 3
[backup.datasets.server]
container = "shop_db"
database = "shop"
not_empty = ["public.people"]
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "backup.toml"
    path.write_text(text)
    return path


def test_a_file_holding_only_the_table_names_itself(tmp_path: Path) -> None:
    document = load_backup(_write(tmp_path, '[backup]\nname = "traccar"' + DATASET))

    dataset = document.dataset("primary")
    assert (document.product, dataset.keep_last, dataset.material) == ("traccar", 3, "")
    assert dataset.server is not None and dataset.server.user == "postgres"


def test_a_mistake_elsewhere_in_the_descriptor_does_not_stop_a_backup(
    tmp_path: Path,
) -> None:
    text = 'product = "shop"\n[ingress]\nnonsense = 1\n[backup]' + DATASET

    assert load_backup(_write(tmp_path, text)).product == "shop"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (('kind = "postgres"', 'kind = "volume"'), SpecError),
        (('container = "shop_db"', 'container = "a b"'), SpecError),
        (('database = "shop"', 'database = "shop"\npassword_env = "X"'), SpecError),
        (('["public.people"]', '["users"]'), SpecError),
        (('not_empty = ["public.people"]', ""), SpecError),
        (("keep_last = 3", "keep_lats = 3"), UnknownFieldError),
        (
            ('kind = "postgres"', 'kind = "postgres"\nverify = ["row_counts"]'),
            SpecError,
        ),
    ],
)
def test_a_bad_table_is_refused(
    tmp_path: Path, change: tuple[str, str], error: type[Exception]
) -> None:
    text = '[backup]\nname = "shop"' + DATASET.replace(*change)

    with pytest.raises(error):
        load_backup(_write(tmp_path, text))


def test_a_descriptor_without_the_new_fields_keeps_its_canonical_bytes() -> None:
    spec = ProductDeploymentSpec.load(ROOT / "deploy/product.toml")
    text = spec.to_canonical_document().canonical_bytes().decode()

    for name in ('"server"', '"keep_last"', '"before_deploy"'):
        assert name not in text


def test_the_off_site_lines_of_the_two_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    far = 'keep_last = 3\noffsite = "FAR"\noffsite_recipients = "not-a-list"'
    text = '[backup]\nname = "shop"' + DATASET.replace("keep_last = 3", far)
    path = _write(tmp_path, text)
    document = load_backup(path)
    fault = document.dataset("primary").offsite_recipients_fault
    run = ["--descriptor", str(path), "backup-run", "--dataset", "primary"]

    assert cli.main([*run, "--environment", "test"]) == cli.EXIT_REFUSED
    said = capsys.readouterr()
    assert said.err == f"error: the copy would be refused: {fault}\n"
    assert "DRY RUN" in said.out

    class Whole:
        backup_datasets = document.datasets

    monkeypatch.setattr(cli, "_load", lambda _: Whole())
    assert cli.main(["--descriptor", str(path), "backup"]) == cli.EXIT_OK
    assert (
        " days old\n  off-site opened  at most 90 days old\n  backup cadence"
        in capsys.readouterr().out
    )
