"""A finished message keeps its text, with its one-time part replaced.

The guard of ``communication_dispatches`` lets one more change through: on a
finished, unredacted row, the sealed part of the text becomes "link sent".
Nothing else may move with it.

Revision ID: 0061_link_sent
Revises: 0060_company_calendar
"""

from __future__ import annotations

from alembic import op

revision = "0061_link_sent"
down_revision = "0060_company_calendar"
branch_labels = None
depends_on = None

_LINK_SENT_ONLY = r"""
  ELSIF content_changed AND OLD.status = ANY (terminal)
        AND NEW.status = OLD.status AND OLD.redacted_at IS NULL
        AND OLD.text_body ~ '\{\{sealed:[^}]+\}\}'
        AND NEW.text_body = regexp_replace(
              OLD.text_body, '\{\{sealed:[^}]+\}\}', 'link sent', 'g')
        AND (NEW.address, NEW.subject, NEW.html_body, NEW.headers, NEW.attachments)
            IS NOT DISTINCT FROM
            (OLD.address, OLD.subject, OLD.html_body, OLD.headers, OLD.attachments)
  THEN
    NULL;"""


def _guard(extra: str) -> str:
    return f"""
CREATE OR REPLACE FUNCTION public.communication_dispatches_guard()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  content_changed boolean;
  terminal constant text[] := ARRAY['sent','failed','dead','suppressed','history'];
BEGIN
  content_changed :=
    (NEW.address, NEW.subject, NEW.text_body, NEW.html_body, NEW.headers,
     NEW.attachments)
    IS DISTINCT FROM
    (OLD.address, OLD.subject, OLD.text_body, OLD.html_body, OLD.headers,
     OLD.attachments);
  IF OLD.redacted_at IS NOT NULL AND NEW.redacted_at IS DISTINCT FROM OLD.redacted_at
  THEN
    RAISE EXCEPTION 'communication_dispatches: redacted_at is one-way'
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status = 'pending'
        AND NEW.status IN ('sent','failed','dead','suppressed'))
    OR (OLD.status = 'dead' AND NEW.status = 'pending'
        AND OLD.redacted_at IS NULL)
  ) THEN
    RAISE EXCEPTION 'communication_dispatches: status % -> % is not allowed',
      OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.redacted_at IS NULL AND NEW.redacted_at IS NOT NULL THEN
    IF NOT (OLD.status = ANY (terminal)) OR NEW.status <> OLD.status THEN
      RAISE EXCEPTION
        'communication_dispatches: redaction needs an already-terminal status, '
        'unchanged' USING ERRCODE = 'check_violation';
    END IF;{extra}
  ELSIF content_changed THEN
    RAISE EXCEPTION 'communication_dispatches: content is immutable'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$fn$;
"""


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_guard(_LINK_SENT_ONLY))


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_guard(""))
