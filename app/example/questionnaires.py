"""A declared questionnaire, filled in at ``/questionnaires/site_visit`` of the
staff pages (``dotmac-forms``)."""

from __future__ import annotations

from dotmac_forms.contracts import FieldType
from dotmac_forms.definitions import (
    Question,
    Questionnaire,
    Section,
    declare_questionnaire,
)

SITE_VISIT = Questionnaire(
    "site_visit",
    "Site visit",
    (
        Section(
            "visit",
            "Visit",
            (
                Question("visited_on", "Date", FieldType.DATE, required=True),
                Question(
                    "outcome",
                    "Outcome",
                    FieldType.SINGLE_CHOICE,
                    required=True,
                    options=(("done", "Done"), ("again", "Go again")),
                ),
                Question("note", "Note", FieldType.LONG_TEXT),
            ),
        ),
    ),
)


def install() -> None:
    declare_questionnaire(SITE_VISIT)
