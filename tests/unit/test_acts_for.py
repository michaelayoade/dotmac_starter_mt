"""A run has its own rights or a person's, never both (not run yet)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import (
    acting_for,
    job_run,
    run_requester,
    signed_in_person,
)
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.jobs import JobSpec, JobSpecError
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_kernel.planes import ModulePlane
from sqlalchemy.orm import Session


def _job(**more: object) -> JobSpec:
    return JobSpec(
        code="sweep",
        handler="demo.jobs:sweep",
        plane=ModulePlane.TENANT,
        interval_seconds=60,
        **more,  # type: ignore[arg-type]
    )


def test_a_job_never_has_both_its_own_and_a_persons_rights() -> None:
    with pytest.raises(JobSpecError, match="never both"):
        _job(acts_for="stored_person", permissions=("demo.thing.change",))
    with pytest.raises(JobSpecError, match="acts_for"):
        _job(acts_for="anyone")
    with pytest.raises(JobSpecError, match="stored_person"):
        _job(acts_for="stored_person")


def test_a_run_acts_for_nobody_but_its_requester() -> None:
    asked = uuid4()
    catalogue = PermissionCatalogue((), job_acts_for=(("demo.sweep", "requester"),))
    install_permissions(catalogue)
    with job_run("demo.sweep"), run_requester(str(asked), "customer"):
        for person, audience in ((uuid4(), "customer"), (asked, "staff")):
            with (
                pytest.raises(ForbiddenError, match="that person"),
                acting_for(
                    Session(),
                    person_id=person,
                    audience=audience,
                    label="x",
                    tenant_id=uuid4(),
                ),
            ):
                pass


@pytest.mark.parametrize("job", [None, "demo.sweep"])
def test_nobody_is_acted_for_without_the_declaration(job: str | None) -> None:
    db = Session()
    outer = job_run(job) if job else None
    if outer:
        outer.__enter__()
    try:
        with (
            pytest.raises(ForbiddenError),
            acting_for(
                db,
                person_id=uuid4(),
                audience="staff",
                label="x",
                tenant_id=uuid4(),
            ),
        ):
            pass
        assert signed_in_person(db) is None
    finally:
        if outer:
            outer.__exit__(None, None, None)
