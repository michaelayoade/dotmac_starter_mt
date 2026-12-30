"""A dataset is declared with the kernel alone and collected by reporting in an
application that installs the contributions when it is composed."""

from __future__ import annotations

import subprocess
import sys

import pytest
from dotmac_durable_timers import module as timers_module
from dotmac_files import module as files_module
from dotmac_kernel import datasets as declared
from dotmac_kernel.contributions import (
    ContributionError,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_reporting import datasets
from dotmac_reporting.manifest import module as reporting_module
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _Reader:
    def count(self, db, scope, query):
        return 0

    def page(self, db, scope, query):
        return declared.DatasetPage(())


THINGS = declared.Dataset(
    "things.items",
    "Items",
    (declared.SourceColumn("name"),),
    "things.items.read",
    _Reader(),
)


@pytest.fixture
def restored(monkeypatch):
    monkeypatch.setattr("dotmac_kernel.contributions._active", None)


def _things(code="things", dataset=THINGS):
    return ModuleManifest(
        code=code, version="1", contract_version=2, datasets=(dataset,)
    )


def test_a_module_declares_a_dataset_without_knowing_reporting(restored):
    manifests = [files_module, timers_module, reporting_module, _things()]
    app = FastAPI()
    install_contributions(ContributionRegistry(manifests))

    @app.get("/datasets")
    def listed():
        return [item.code for item in datasets.datasets()]

    assert TestClient(app).get("/datasets").json() == [
        "durable_timers.runs",
        "files.stored",
        "things.items",
    ]
    for owner in (files_module, timers_module, _things()):
        assert "reporting" not in owner.dependencies


def test_a_disabled_module_offers_no_dataset(restored):
    install_contributions(
        ContributionRegistry([files_module, _things()]), frozenset({"things"})
    )
    assert [item.code for item in datasets.datasets()] == ["files.stored"]


def test_a_dataset_is_declared_once_and_under_its_modules_code(restored):
    with pytest.raises(ContributionError, match="under its own code"):
        ContributionRegistry([_things("other")])
    with pytest.raises(ContributionError, match="declared twice"):
        ContributionRegistry([_things(), _things()])


def test_declaring_loads_no_reporting():
    code = (
        "import sys, dotmac_kernel.datasets;" "print('dotmac_reporting' in sys.modules)"
    )
    found = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert found.stdout.strip() == "False"
