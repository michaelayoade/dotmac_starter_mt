"""A kept process with one approval gets a second approver, for the step of the
module whose process it is: only this module writes its own tables.

Call `add_second_approver` in that module's migration, which declares
``approval_processes.v1``. Every company at once, by the tables' owner.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_TABLE = "mod_approvals.process_definitions"
_CODE = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)+")

#: One approval in the whole list of steps, however it is written.
_ONE = """
CREATE OR REPLACE FUNCTION pg_temp.ex_one_approval(steps jsonb) RETURNS boolean
LANGUAGE sql AS $$
    SELECT coalesce(sum(coalesce((s->>'how_many')::int, 1)), 0) = 1
    FROM jsonb_array_elements(coalesce(steps, '[]'::jsonb)) AS s
    WHERE s->>'kind' = 'approval'
$$
"""

_SECOND = """
CREATE OR REPLACE FUNCTION pg_temp.ex_second(steps jsonb) RETURNS jsonb
LANGUAGE sql AS $$
    SELECT steps || jsonb_build_array(jsonb_build_object(
        'kind', 'approval',
        'label', 'Secondary approver was added, check who it is',
        'who', coalesce(
            (SELECT jsonb_agg(w)
             FROM jsonb_array_elements(steps) AS s,
                  jsonb_array_elements(s->'who') AS w
             WHERE s->>'kind' = 'approval' AND w->>'kind' = 'role'),
            jsonb_build_array(jsonb_build_object(
                'kind', 'manager_with_authority', 'ref', ''))
        ),
        'how_many', 1,
        'due_in_days', NULL
    ))
$$
"""

_DOCUMENT = """
CREATE OR REPLACE FUNCTION pg_temp.ex_with_second(document jsonb) RETURNS jsonb
LANGUAGE plpgsql AS $$
DECLARE
    asked jsonb := jsonb_build_object(
        'fact', 'needs_secondary', 'operator', 'equals', 'value', true);
    path jsonb;
    paths jsonb := '[]'::jsonb;
    changed boolean := false;
BEGIN
    -- already says who is second, so an administrator has decided
    IF jsonb_path_exists(document, '$.paths[*].when[*] ? (@.fact == "needs_secondary")')
    THEN
        RETURN NULL;
    END IF;
    FOR path IN SELECT * FROM jsonb_array_elements(document->'paths') LOOP
        IF NOT coalesce((path->>'no_approval_needed')::boolean, false)
           AND pg_temp.ex_one_approval(path->'steps')
        THEN
            paths := paths || jsonb_build_array(path || jsonb_build_object(
                'when', (path->'when') || jsonb_build_array(asked),
                'steps', pg_temp.ex_second(path->'steps')));
            changed := true;
        END IF;
        paths := paths || jsonb_build_array(path);
    END LOOP;
    IF NOT coalesce((document->>'otherwise_no_approval')::boolean, false)
       AND pg_temp.ex_one_approval(document->'otherwise')
    THEN
        paths := paths || jsonb_build_array(jsonb_build_object(
            'when', jsonb_build_array(asked),
            'steps', pg_temp.ex_second(document->'otherwise'),
            'no_approval_needed', false));
        changed := true;
    END IF;
    IF NOT changed THEN
        RETURN NULL;
    END IF;
    RETURN jsonb_set(document, '{paths}', paths);
END
$$
"""


def _upgrade(codes: str, step: str) -> str:
    # each new version is put in the history as the system's own act
    return f"""
WITH added AS (
INSERT INTO {_TABLE}
    (id, tenant_id, process_code, version, document, created_by, published_at)
SELECT gen_random_uuid(), newest.tenant_id, newest.process_code,
       newest.version + 1, newest.added::json,
       '00000000-0000-0000-0000-000000000000'::uuid, now()
FROM (
    SELECT DISTINCT ON (tenant_id, process_code)
           tenant_id, process_code, version,
           pg_temp.ex_with_second(document::jsonb) AS added
    FROM {_TABLE}
    WHERE version IS NOT NULL
      AND process_code IN ({codes})
    ORDER BY tenant_id, process_code, version DESC
) AS newest
WHERE newest.added IS NOT NULL
RETURNING tenant_id, process_code, version
)
INSERT INTO public.audit_events
    (id, tenant_id, actor_type, actor_id, action, entity_type, entity_id, details)
SELECT gen_random_uuid(), tenant_id, 'system', '{step}',
       'approvals.definition_published', 'approvals.process', process_code,
       jsonb_build_object('version', version, 'added', 'secondary approver')
FROM added
"""  # noqa: S608


_FORCED = (_TABLE, "public.audit_events")


def statements(process_codes: Sequence[str], *, step: str) -> tuple[str, ...]:
    """What `add_second_approver` runs between lifting and forcing row security."""
    for name in process_codes:
        if not _CODE.fullmatch(name):
            raise ValueError(f"not a process: {name!r}")
    if not process_codes or not step.isidentifier():
        raise ValueError("name the processes and the step")
    codes = ", ".join(f"'{name}'" for name in process_codes)
    return (_ONE, _SECOND, _DOCUMENT, _upgrade(codes, step))


def add_second_approver(process_codes: Sequence[str], *, step: str) -> None:
    from alembic import op  # only while a step runs: this name is on the front

    *helpers, upgrade = statements(process_codes, step=step)
    for helper in helpers:
        op.execute(helper)
    # every company's rows: forced row security would hide them from the owner
    for table in _FORCED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(upgrade)
    for table in _FORCED:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


__all__ = ["add_second_approver", "statements"]
