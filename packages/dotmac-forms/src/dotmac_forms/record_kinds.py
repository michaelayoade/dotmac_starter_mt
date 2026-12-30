"""The definitions of forms's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    day,
    existing,
    kept,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_forms.models import Form, FormSubmission

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("forms.form.read", "See form records.", ("admin",)),
    PermissionSpec("forms.form.change", "Change form records.", ("admin",)),
    PermissionSpec("forms.submission.read", "See form submission records.", ("admin",)),
    PermissionSpec(
        "forms.submission.change", "Change form submission records.", ("admin",)
    ),
)

existing(
    Form,
    kind(
        "intake_form",
        "Form",
        read="forms.form.read",
        change="forms.form.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="retired_on",
        never_from_file="Its questions are added on the form's own page.",
    ),
    forms=True,  # made and renamed by `making`
    name=text("Name", 200, uses=Use.LIST | Use.SEARCH | Use.FORM),
    retired_on=day("Retired on", uses=Use.LIST | Use.FILTER),
)

# No change history: the public form is sent with nobody signed in, which a
# recorded table refuses.
audited(record=False, private=("subject_ref", "submitted_by_ref"))(FormSubmission)
existing(
    FormSubmission,
    kind(
        "form_submission",
        "Form submission",
        read="forms.submission.read",
        change="forms.submission.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="submission_key",
        ends=kept("what somebody sent in"),
        made_by=(
            "forms:POST /public-form/{opening_id}",
            "dotmac_forms.service:submit_form",
        ),
    ),
    submission_key=text("Submission key", 255),
)
