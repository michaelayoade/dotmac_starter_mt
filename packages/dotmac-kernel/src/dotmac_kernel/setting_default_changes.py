"""A changed default: one line in a migration step (D-1667).

A default is never stored; only somebody's choice is a row. So a default that
changes would arrive at every installation at its upgrade. The step of the
module that owns the setting says what happens to those that already run::

    default_changed("sales", "unpaid_days", 0, 7,
                    existing="keeps", step=revision)

* ``follows``: the new value holds from now; the settings' history says so.
* ``keeps``: they keep the old value, written as the platform's row. It is
  compulsory where the new value opens access, sends something, moves or asks
  money, or deletes or ends something sooner.

An installation without organisations is new: nothing is written. An
organisation's own row is never touched. ``scripts/setting_defaults.py`` finds
a changed default without this line. A narrower rule is a step of its own.
"""

from __future__ import annotations

import json
from typing import Final, Literal
from uuid import uuid4

import sqlalchemy as sa

from dotmac_kernel.migrations.row_security import require_every_organisation

#: How the history names the step: what `change_reason` starts with.
REASON: Final = "default changed: "


def stored_form(value: object) -> tuple[str, str | None, str | None]:
    """``value`` as (value type, ``value_text``, ``value_json``)."""
    if isinstance(value, bool):
        return "boolean", "true" if value else "false", None
    if isinstance(value, int):
        return "integer", str(value), None
    if isinstance(value, str):
        return "string", value, None
    if isinstance(value, dict):
        return "json", None, json.dumps(value)
    if isinstance(value, list):
        return "list", None, json.dumps(value)
    raise ValueError(
        f"default_changed can't store a {type(value).__name__}: write a step of its own"
    )


def default_changed(
    domain: str,
    key: str,
    old: object,
    new: object,
    *,
    existing: Literal["follows", "keeps"],
    step: str,
) -> None:
    """Say in a migration step that the default of ``domain``/``key`` moved
    from ``old`` to ``new``. Plain statements only, so it works offline too."""
    from alembic import op

    if existing not in ("follows", "keeps"):
        raise ValueError('existing is "follows" or "keeps"')
    if old == new and type(old) is type(new):
        raise ValueError(f"the default of {domain}/{key} did not change")
    value_type, text, document = stored_form(old)
    after_type, after_text, after_document = stored_form(new)
    if after_type != value_type:
        raise ValueError(f"the default of {domain}/{key} changed its type")

    postgresql = op.get_context().dialect.name == "postgresql"
    schema = "public." if postgresql else ""
    if postgresql:
        require_every_organisation("default changed")

    organisation = f"EXISTS (SELECT 1 FROM {schema}tenants)"  # noqa: S608
    platform = "s.tenant_id IS NULL AND s.domain = :domain AND s.key = :key"
    insert = (
        f"INSERT INTO {schema}domain_setting_history (id, tenant_id, domain, "
        "key, setting_id, action, value_before, value_after, secret_changed, "
        "changed_at, change_reason) "
    )
    names = {"domain": str(domain), "key": key, "reason": REASON + step}

    def run(statement: str, **values: object) -> None:
        binds = []
        for name, value in {**names, **values}.items():
            if f":{name}" not in statement:
                continue
            kind = sa.Uuid() if name in ("id", "row") else sa.Text()
            binds.append(sa.bindparam(name, value, type_=kind))
        op.execute(sa.text(statement).bindparams(*binds))

    if existing == "follows":
        # where a platform row is there, nothing changes for anybody by this.
        # A step run again says nothing twice: the date it holds since stays.
        run(
            f"{insert}SELECT :id, NULL, :domain, :key, NULL, 'update', "  # noqa: S608
            "CAST(:before AS TEXT), CAST(:after AS TEXT), false, "
            "CURRENT_TIMESTAMP, :reason "
            f"WHERE {organisation} AND NOT EXISTS (SELECT 1 FROM "
            f"{schema}domain_settings s WHERE {platform}) AND NOT EXISTS (SELECT 1 "
            f"FROM {schema}domain_setting_history h WHERE h.tenant_id IS NULL "
            "AND h.domain = :domain AND h.key = :key "
            "AND h.change_reason = :reason)",
            id=uuid4(),
            before=text if document is None else document,
            after=after_text if after_document is None else after_document,
        )
        return

    # A row the start wrote (one line, created, by nobody) holds what runs here:
    # the step's line on it makes it stay.
    held = "COALESCE(s.value_text, CAST(s.value_json AS TEXT))"
    run(
        f"{insert}SELECT :id, NULL, s.domain, s.key, s.id, 'update', {held}, "  # noqa: S608
        f"{held}, false, CURRENT_TIMESTAMP, :reason "
        f"FROM {schema}domain_settings s WHERE {platform} AND {organisation} "
        "AND NOT s.is_secret "
        f"AND (SELECT count(*) FROM {schema}domain_setting_history h "
        "WHERE h.setting_id = s.id) = 1 "
        f"AND EXISTS (SELECT 1 FROM {schema}domain_setting_history h "
        "WHERE h.setting_id = s.id AND h.action = 'create' "
        "AND h.changed_by_party_id IS NULL AND h.change_reason IS NULL "
        "AND h.request_id IS NULL)",
        id=uuid4(),
    )
    row = uuid4()
    stored = "CAST(:document AS jsonb)" if postgresql else ":document"
    run(
        f"INSERT INTO {schema}domain_settings (id, tenant_id, scope_kind, domain, "  # noqa: S608
        "key, value_type, value_text, value_json, is_secret, is_active, "
        "created_at, updated_at) "
        f"SELECT :row, NULL, 'platform', :domain, :key, :value_type, :text, "
        f"{stored}, false, true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
        f"WHERE {organisation} AND NOT EXISTS (SELECT 1 FROM "
        f"{schema}domain_settings s WHERE {platform})",
        row=row,
        value_type=value_type,
        text=text,
        document=document,
    )
    # the same value before and after: what holds did not change
    run(
        f"{insert}SELECT :id, NULL, s.domain, s.key, s.id, 'create', {held}, "  # noqa: S608
        f"{held}, false, CURRENT_TIMESTAMP, :reason "
        f"FROM {schema}domain_settings s WHERE s.id = :row",
        id=uuid4(),
        row=row,
    )


__all__ = ["REASON", "default_changed", "stored_form"]
