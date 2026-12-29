"""Public typed surface for ``dotmac-forms``."""

from pathlib import Path

from dotmac_forms.contracts import (
    AnswerInput,
    ContractError,
    FieldDefinition,
    FieldType,
    FormDefinition,
    OptionDefinition,
    SectionDefinition,
    SubmissionRequest,
)
from dotmac_forms.definitions import (
    Question,
    Questionnaire,
    Section,
    publish_questionnaire,
)
from dotmac_forms.manifest import module
from dotmac_forms.migrations import versions_dir
from dotmac_forms.openings import HAND_IN_POINT, PublicHandIn, Told
from dotmac_forms.prerequisites import QUESTIONNAIRES_V1
from dotmac_forms.service import (
    FormError,
    FormUnavailable,
    FormValidationError,
    SubmissionConflict,
    SubmissionReceipt,
    add_field,
    add_option,
    add_section,
    create_draft_version,
    create_form,
    publish_version,
    submit_form,
)

__version__ = "0.2.0a1"


def templates_dir() -> Path:
    """This module's pages' templates, for a page of another module that draws
    a form with them."""
    return Path(__file__).resolve().parent / "templates"


__all__ = [
    "AnswerInput",
    "ContractError",
    "FieldDefinition",
    "FieldType",
    "FormDefinition",
    "FormError",
    "FormUnavailable",
    "FormValidationError",
    "HAND_IN_POINT",
    "PublicHandIn",
    "QUESTIONNAIRES_V1",
    "Question",
    "Questionnaire",
    "Section",
    "Told",
    "publish_questionnaire",
    "templates_dir",
    "OptionDefinition",
    "SectionDefinition",
    "SubmissionConflict",
    "SubmissionReceipt",
    "SubmissionRequest",
    "__version__",
    "add_field",
    "add_option",
    "add_section",
    "create_draft_version",
    "create_form",
    "module",
    "publish_version",
    "submit_form",
    "versions_dir",
]
