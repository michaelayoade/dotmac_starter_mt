"""A retired module stays retired, and what it left behind stays usable.

`dotmac-service-catalog` left the active composition on 2026-12-27 (ADR-0058,
amended). Databases may hold its released step and its tables, so the step stays
and its names stay reserved; nothing installs, composes or publishes it again.
A module retired later adds one row to `RETIRED`.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tomllib
from configparser import ConfigParser
from pathlib import Path
from types import ModuleType

import pytest
from dotmac_kernel.migrations.gate import scan_location
from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER

ROOT = Path(__file__).resolve().parents[2]

#: distribution -> (module code, schema, prefix, released step, released versions)
RETIRED = {
    "dotmac-service-catalog": (
        "service_catalog",
        "mod_svc_cat",
        "sc",
        "sc_0001_technical_catalog",
        ("0.1.0a1",),
    ),
    "dotmac-finance": (
        "finance",
        "mod_finance",
        "fn",
        "fn_0001_asset_accounting",
        ("0.1.0a1", "0.2.0a1"),
    ),
}


def _script(name: str) -> ModuleType:
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"retired_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _history(distribution: str) -> Path:
    import_name = distribution.replace("-", "_")
    source = ROOT / "packages" / distribution / "src" / import_name
    return source / "migrations/versions"


@pytest.mark.parametrize("distribution", sorted(RETIRED))
def test_only_the_history_is_left(distribution: str) -> None:
    package = ROOT / "packages" / distribution
    step = _history(distribution) / f"{RETIRED[distribution][3]}.py"
    assert list((package / "src").rglob("*.py")) == [step]
    assert not (package / "pyproject.toml").exists()


@pytest.mark.parametrize("distribution", sorted(RETIRED))
def test_nothing_installs_or_publishes_it(distribution: str) -> None:
    import_name = distribution.replace("-", "_")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    assert distribution not in project["tool"]["poetry"]["dependencies"]
    assert import_name not in (ROOT / "pyproject.toml").read_text("utf-8")
    allowlist = json.loads((ROOT / ".github/release-modules.json").read_text("utf-8"))
    assert distribution not in allowlist["modules"]
    for name in ("release-module.yml", "recover-module-release.yml"):
        workflow = (ROOT / ".github/workflows" / name).read_text("utf-8")
        assert f"- {distribution}\n" not in workflow
    composed = (ROOT / "app/example/modules.py").read_text("utf-8")
    assert import_name not in composed


@pytest.mark.parametrize("distribution", sorted(RETIRED))
def test_its_names_stay_reserved(distribution: str) -> None:
    code, schema, prefix, _step, _versions = RETIRED[distribution]
    owners = [o for o in MIGRATION_OWNER_LEDGER if o.owner == code]
    assert [(o.db_schema, o.prefix, o.branch_label) for o in owners] == [
        (schema, prefix, code)
    ]
    for manifest in (ROOT / "packages").glob("*/src/*/manifest.py"):
        text = manifest.read_text("utf-8")
        assert f'code="{code}"' not in text, manifest
        assert f'short_code="{schema.removeprefix("mod_")}"' not in text, manifest


@pytest.mark.parametrize("distribution", sorted(RETIRED))
def test_a_database_that_ran_the_step_can_still_load_it(distribution: str) -> None:
    code, _schema, _prefix, step, _versions = RETIRED[distribution]
    ini = ConfigParser()
    ini.read(ROOT / "app/example/alembic.ini")
    here = str(ROOT / "app/example")
    raw = ini.get("alembic", "version_locations", raw=True).replace("%(here)s", here)
    assert _history(distribution).resolve() in {Path(p).resolve() for p in raw.split()}
    (record,) = scan_location(_history(distribution))
    assert record.revision == step
    assert record.branch_labels == (code,)


@pytest.mark.parametrize("distribution", sorted(RETIRED))
def test_its_old_tag_is_governed_and_nothing_new_can_be_published(
    distribution: str,
) -> None:
    writer = _script("write_release_record")
    assert distribution in writer.RETIRED_MODULE_DISTRIBUTIONS
    assert distribution not in writer.module_release_targets()
    legacy = writer.MODULE_RELEASE_LEGACY.read_text(encoding="utf-8")
    verified = writer.parse_module_release_verifications(
        writer.MODULE_RELEASE_VERIFICATIONS.read_text(encoding="utf-8")
    )
    # each old tag is in the list where it belongs: verified, or legacy
    for version in RETIRED[distribution][4]:
        tag = f"{distribution}-v{version}"
        if tag in writer.RETIRED_VERIFIED_RELEASES:
            assert tag in verified
        else:
            assert tag in writer.parse_legacy_module_tags(legacy)
    # a later tag of a retired name is in neither inventory, so it is refused
    empty = json.dumps(
        {"$comment": "", "schema": "ModuleReleaseVerifications.v1", "releases": []}
    )
    rows = writer.parse_legacy_module_tags(legacy)
    live = {
        name: (row["tag_object"], row["peeled_commit"]) for name, row in rows.items()
    }
    live[f"{distribution}-v9.9.9"] = ("0" * 40, "1" * 40)
    with pytest.raises(writer.ReleaseRecordError, match="inventory differs"):
        writer.validate_module_release_inventory(
            empty, legacy, live=live, evidence={}, authority_history=set()
        )


def _ledger_without(writer: ModuleType, *gone: str) -> tuple[str, set[str]]:
    """The real verified ledger, and the release list without ``gone``."""
    text = writer.MODULE_RELEASE_VERIFICATIONS.read_text(encoding="utf-8")
    return text, writer.module_release_targets() - set(gone)


def _finance_row(text: str) -> dict:
    (row,) = [
        row
        for row in json.loads(text)["releases"]
        if row["distribution"] == "dotmac-finance"
    ]
    return row


def test_a_verified_release_of_a_retired_module_is_still_read() -> None:
    writer = _script("write_release_record")
    text, targets = _ledger_without(writer, "dotmac-finance")

    rows = writer.parse_module_release_verifications(text, targets=targets)

    assert "dotmac-finance-v0.2.0a1" in rows
    writer.require_module_release_verifications_append_only(text, text, targets=targets)


def test_no_other_row_of_a_retired_module_is_read() -> None:
    writer = _script("write_release_record")
    text, targets = _ledger_without(writer, "dotmac-finance")
    document = json.loads(text)
    later = dict(_finance_row(text))
    later["version"] = "0.3.0a1"
    later["tag"] = "dotmac-finance-v0.3.0a1"
    later["sha256"] = {"dotmac_finance-0.3.0a1-py3-none-any.whl": "c" * 64}
    document["releases"].append(later)

    with pytest.raises(writer.ReleaseRecordError, match="not one governed"):
        writer.parse_module_release_verifications(json.dumps(document), targets=targets)


def test_another_module_off_the_list_still_stops_the_ledger() -> None:
    writer = _script("write_release_record")
    text, targets = _ledger_without(writer, "dotmac-finance", "dotmac-inventory")

    with pytest.raises(writer.ReleaseRecordError, match="not one governed"):
        writer.parse_module_release_verifications(text, targets=targets)


def test_the_row_of_a_retired_module_is_not_written_anew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = _script("write_release_record")
    text, targets = _ledger_without(writer, "dotmac-finance")
    monkeypatch.setattr(writer, "module_release_targets", lambda: targets)
    row = _finance_row(text)
    ((wheel, digest),) = row["sha256"].items()
    record = {
        key: row[key]
        for key in (
            "distribution",
            "version",
            "tag",
            "tag_object",
            "peeled_commit",
            "verification_run_id",
            "source_run_id",
            "release_authority_digest",
            "smoke_dependency_wheels",
        )
    } | {"wheel_filename": wheel, "wheel_sha256": digest}
    empty = json.loads(text) | {"releases": []}

    with pytest.raises(writer.ReleaseRecordError, match="not written anew"):
        writer.add_module_release_verification(json.dumps(empty), **record)
    later = record | {
        "version": "0.3.0a1",
        "tag": "dotmac-finance-v0.3.0a1",
        "wheel_filename": "dotmac_finance-0.3.0a1-py3-none-any.whl",
    }
    with pytest.raises(writer.ReleaseRecordError, match="not one governed"):
        writer.add_module_release_verification(text, **later)


def test_a_history_folder_is_outside_the_import_rule_until_code_returns(
    tmp_path: Path,
) -> None:
    edges = _script("module_edges")
    source = tmp_path / "packages/dotmac-gone/src/dotmac_gone"
    versions = source / "migrations/versions"
    versions.mkdir(parents=True)
    (versions / "go_0001_old.py").write_text("", encoding="utf-8")
    assert not edges._holds_code(source)
    (source / "record_kinds.py").write_text("", encoding="utf-8")
    assert edges._holds_code(source)


#: Retired with their source kept (28 December 2026, left over): no app composes
#: one, and an app that ran its steps still upgrades. Module code by package.
RETIRED_IN_PLACE = {
    "dotmac-documents": "documents",
    "dotmac-service-orders": "service_orders",
    "dotmac-sites": "sites",
}


@pytest.mark.parametrize("distribution", sorted(RETIRED_IN_PLACE))
def test_a_module_retired_in_place_is_composed_nowhere_and_upgrades(
    distribution: str,
) -> None:
    import_name = distribution.replace("-", "_")
    composed = (ROOT / "app/example/modules.py").read_text("utf-8")
    assert f"from {import_name}" not in composed
    assert f'"{RETIRED_IN_PLACE[distribution]}": _RETIRED' in composed
    assert _history(distribution).is_dir()
    ini = (ROOT / "app/example/alembic.ini").read_text("utf-8")
    assert f"packages/{distribution}/src/{import_name}/migrations/versions" in ini
    assert "retired" in (ROOT / "packages" / distribution / "README.md").read_text(
        "utf-8"
    )
