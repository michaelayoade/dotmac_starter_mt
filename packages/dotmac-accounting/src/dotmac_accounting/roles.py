"""The account of a booking line that names what it is for.

The owner's role catalogue says which roles there are, the company's posting
rules (``rules.<owner>``) which account each one is, and the output-tax timing
whether tax waits for payment. A line a company has not mapped is refused.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import (
    LedgerRefusal,
    Line,
    declare_account_class,
    role_account,
)
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.models import Account, AccountCategory
from dotmac_accounting.posting_catalogue import (
    WILDCARD,
    RoleCatalogue,
    RoleCatalogueRegistry,
)
from dotmac_accounting.posting_config import Rules, _entries, _phase_maps
from dotmac_accounting.posting_contract import ISSUE_DATE_KEY
from dotmac_accounting.posting_settings import (
    AT_ISSUE,
    OUTPUT_TAX_TIMING,
    parse_timing_rows,
    rules_spec,
    timing_in_force,
)
from dotmac_accounting.used_accounts import as_settled
from dotmac_accounting.written_order import BY_CODE as BY_CODE
from dotmac_accounting.written_order import written_order

#: The key that names one real bank account. The ``*`` rule never answers it:
#: that would put the money of a named bank with any other.
DESTINATION: Final = "destination"
#: Modules that keep bank accounts: ``target(db, tenant_id, code)`` is the
#: ledger account of the bank account of that code, or "".
DESTINATION_ACCOUNTS: Final = "accounting.destination_accounts"


def _by_code(db: Session, tenant_id: UUID, line: Line) -> Line:
    if line.role != BY_CODE:
        return line
    code = keys_of(line).get("code", "")
    found = db.scalar(
        select(Account.id).where(Account.tenant_id == tenant_id, Account.code == code)
    )
    if found is None:
        raise LedgerRefusal(f"There is no ledger account {code}.")
    return replace(line, account_id=found, role="", keys=(), as_settled=False)


@dataclass(frozen=True, slots=True)
class _Found:
    line: Line
    account_id: UUID
    #: (key name, key value, issued on) of tax that is netted to one line.
    group: tuple[str, str, str] | None = None


def keys_of(line: Line) -> dict[str, str]:
    """What chooses among a role's accounts, such as a tax code."""
    return dict(getattr(line, "keys", ()) or ())


def _lookup(
    rules: dict[str, Any], role: str, name: str | None, value: str, wildcard: bool
) -> str | None:
    entry = rules.get(role)
    if entry is None:
        return None
    if name is None:
        return entry if isinstance(entry, str) else None
    if isinstance(entry, str):
        return None
    values = entry.get(name, {})
    found = values.get(value)
    if found is None and wildcard:
        found = values.get(WILDCARD)
    return found


def _by_rule_or_code(
    db: Session, tenant_id: UUID, rules: Rules, role: str, value: str
) -> str | None:
    """The account of a named bank: the rule by that name, else the bank account
    a module holds under that code."""
    if found := _lookup(rules, role, DESTINATION, value, False):
        return found
    try:
        givers: Any = active_contributions(DESTINATION_ACCOUNTS)
    except ContributionError:
        # a process that composed nothing has no bank accounts
        givers = ()
    for partner in givers:
        if held := partner.target(db, tenant_id, value):
            return str(held)
    return None


def _by_its_id(db: Session, tenant_id: UUID, value: str) -> str | None:
    """An account named by its own id."""
    try:
        own = UUID(value)
    except ValueError:
        return None
    mine = db.scalar(
        select(Account.id).where(Account.tenant_id == tenant_id, Account.id == own)
    )
    return None if mine is None else str(mine)


def _named_bank(
    db: Session, tenant_id: UUID, rules: Rules, role: str, value: str
) -> str | None:
    return _by_rule_or_code(db, tenant_id, rules, role, value) or _by_its_id(
        db, tenant_id, value
    )


def only_by_its_id(
    db: Session, tenant_id: UUID, owner: str, role: str, value: str
) -> bool:
    """Whether nothing but the id of an account of these books answers ``value``:
    a document made here may say it, another application may not."""
    if _by_its_id(db, tenant_id, value) is None:
        return False
    return (
        _by_rule_or_code(db, tenant_id, _rules(db, tenant_id, owner), role, value)
        is None
    )


def _rules(db: Session, tenant_id: UUID, owner: str) -> Rules:
    return dict(
        resolve_strict(db, rules_spec(owner), scope=SettingScope.tenant(tenant_id))
        or {}
    )


def _account_of(
    db: Session,
    tenant_id: UUID,
    catalogue: RoleCatalogue,
    rules: dict[str, Any],
    line: Line,
) -> _Found:
    spec = catalogue.roles.get(line.role)
    if spec is None:
        raise LedgerRefusal(f"There is no role {line.role}.")
    if line.as_settled:
        used = as_settled(db, tenant_id, catalogue, line)
        if used is not None:
            return _Found(line, used, None)
    if named := role_account(catalogue.owner, line.role):
        said_of = keys_of(line)
        found = named(db, tenant_id, said_of)
        if found is None:
            of = ", ".join(said_of.values())
            raise LedgerRefusal(
                f"No account is set for {line.role.replace('_', ' ')}"
                f"{f' for {of}' if of else ''}. Set it in the module it belongs to: "
                f"{catalogue.owner}."
            )
        return _Found(line, found, None)
    keys = keys_of(line)
    name = next((key for key in spec.mapping_keys if key in keys), None)
    if spec.mapping_keys and name is None:
        raise LedgerRefusal(
            f"A {line.role} line says one of: {', '.join(spec.mapping_keys)}."
        )
    value = "" if name is None else keys[name]
    group = None
    account: str | None
    if spec.tax_phase is not None and name is not None:
        issued_on = keys.get(ISSUE_DATE_KEY)
        if not issued_on:
            raise LedgerRefusal(f"A {line.role} line says when it was issued.")
        rows = parse_timing_rows(
            resolve_strict(db, OUTPUT_TAX_TIMING, scope=SettingScope.tenant(tenant_id))
        )
        deferred, due = _phase_maps(rules, catalogue)
        if timing_in_force(rows, date.fromisoformat(issued_on)) == AT_ISSUE:
            account, group = due.get((name, value)), (name, value, issued_on)
        else:
            account = (deferred if spec.tax_phase == "deferred" else due).get(
                (name, value)
            )
    elif name == DESTINATION:
        account = _named_bank(db, tenant_id, rules, line.role, value)
    else:
        account = _lookup(rules, line.role, name, value, spec.wildcard_allowed)
    if account is None:
        said = f" for {value}" if value else ""
        use = f"{catalogue.owner}: {line.role.replace('_', ' ')}"
        if name is not None:
            use += f" by {name.replace('_', ' ')}"
        raise LedgerRefusal(
            f"No account is set for {line.role}{said}. Set it on the account's "
            f"page, Use for: {use}."
        )
    return _Found(line, UUID(account), group)


def _admits(
    db: Session, tenant_id: UUID, catalogue: RoleCatalogue, found: list[_Found]
) -> None:
    classes = dict(
        db.execute(
            select(Account.id, AccountCategory.account_class)
            .join(
                AccountCategory,
                (AccountCategory.tenant_id == Account.tenant_id)
                & (AccountCategory.id == Account.category_id),
            )
            .where(
                Account.tenant_id == tenant_id,
                Account.id.in_({item.account_id for item in found}),
            )
        ).all()
    )
    for item in found:
        role = item.line.role
        kind = classes.get(item.account_id)
        if kind is None or not catalogue.roles[role].admits_class(kind):
            raise LedgerRefusal(f"The account set for {role} can't be used for it.")


def unset_roles(
    db: Session,
    tenant_id: UUID,
    owner: str,
    catalogues: RoleCatalogueRegistry | None,
    keys: Mapping[str, str],
) -> list[str]:
    """The roles of ``owner`` that have no account yet for ``keys``, as the
    account's page names them. Nothing is booked."""
    if catalogues is None or owner not in catalogues.owners():
        return []
    rules = _rules(db, tenant_id, owner)
    found = []
    for role, spec in sorted(catalogues.get(owner).roles.items()):
        name = next((key for key in spec.mapping_keys if key in keys), None)
        if role_account(owner, role) is not None:
            continue
        if spec.tax_phase is not None or (spec.mapping_keys and name is None):
            continue
        value = "" if name is None else keys[name]
        found_account = (
            _named_bank(db, tenant_id, rules, role, value)
            if name == DESTINATION
            else _lookup(rules, role, name, value, spec.wildcard_allowed)
        )
        if found_account is None:
            use = f"{owner}: {role.replace('_', ' ')}"
            found.append(use if name is None else f"{use} by {name.replace('_', ' ')}")
    return found


def roles_never_set(
    db: Session, tenant_id: UUID, catalogue: RoleCatalogue
) -> list[str]:
    """The roles of ``catalogue`` that have no account for anything, as the account's
    page names them. One with an account for some values only is not listed."""
    rules = _rules(db, tenant_id, catalogue.owner)
    timing = parse_timing_rows(
        resolve_strict(db, OUTPUT_TAX_TIMING, scope=SettingScope.tenant(tenant_id))
    )
    on_payment = any(when != AT_ISSUE for _, when in timing)
    found = []
    for role, spec in sorted(catalogue.roles.items()):
        if spec.tax_phase == "deferred" and not on_payment:
            continue  # VAT is due when it is invoiced: none waits
        if named := role_account(catalogue.owner, role):
            # chosen by a key: each value has its own there, and none is "the" one
            if spec.mapping_keys or named(db, tenant_id, {}) is not None:
                continue
        elif entry := rules.get(role):
            if isinstance(entry, str) or any(entry.values()):
                continue
        use = f"{catalogue.owner}: {role.replace('_', ' ')}"
        if DESTINATION in spec.mapping_keys:
            use += " (a bank account of the name the sender says answers it too)"
        found.append(use)
    return found


def accounts_of_roles(
    db: Session, tenant_id: UUID, owner: str, roles: Collection[str]
) -> set[UUID]:
    """Every account set for these roles of ``owner``, whatever chooses among them.
    Not those a module keeps on records of its own, one for each value of a key."""
    found = {
        UUID(account)
        for role, _, _, account in _entries(_rules(db, tenant_id, owner))
        if role in roles
    }
    for role in roles:
        named = role_account(owner, role)
        if named and (account := named(db, tenant_id, {})) is not None:
            found.add(account)
    return found


def _netted(found: list[_Found]) -> list[_Found]:
    """Tax due when issued: its two halves are one line, or none."""
    out = [item for item in found if item.group is None]
    groups: dict[tuple[str, str, str], list[_Found]] = {}
    for item in found:
        if item.group is not None:
            groups.setdefault(item.group, []).append(item)
    for members in groups.values():
        net = sum((m.line.debit - m.line.credit for m in members), Decimal(0))
        if not net:
            continue
        first = members[0]
        line = replace(
            first.line, debit=max(net, Decimal(0)), credit=max(-net, Decimal(0))
        )
        out.append(_Found(line, first.account_id))
    return out


def _filled(item: _Found) -> Line:
    """The line on its account. Its keys chose the account and go with the role:
    a line that names an account has none (D-2173)."""
    return replace(
        item.line, account_id=item.account_id, role="", keys=(), as_settled=False
    )


def with_accounts(
    db: Session,
    tenant_id: UUID,
    owner: str,
    catalogues: RoleCatalogueRegistry | None,
    lines: tuple[Line, ...],
) -> tuple[Line, ...]:
    """``lines`` with an account on every one; refused if one has none."""
    if all(line.account_id is not None for line in lines):
        return lines
    first, by_role = written_order(lines)
    named = tuple(_by_code(db, tenant_id, line) for line in first)
    if not by_role:
        return named
    if catalogues is None or owner not in catalogues.owners():
        raise LedgerRefusal(f"No accounts are set for what {owner} books.")
    catalogue = catalogues.get(owner)
    rules = _rules(db, tenant_id, owner)
    found = [_account_of(db, tenant_id, catalogue, rules, line) for line in by_role]
    _admits(db, tenant_id, catalogue, found)
    return named + tuple(_filled(item) for item in _netted(found))


__all__ = [
    "accounts_of_roles",
    "keys_of",
    "only_by_its_id",
    "roles_never_set",
    "unset_roles",
    "with_accounts",
]


def _class_of(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    return (
        db.scalar(
            select(AccountCategory.account_class)
            .join(
                Account,
                (Account.tenant_id == AccountCategory.tenant_id)
                & (Account.category_id == AccountCategory.id),
            )
            .where(Account.tenant_id == tenant_id, Account.id == account_id)
        )
        or ""
    )


declare_account_class(_class_of)
