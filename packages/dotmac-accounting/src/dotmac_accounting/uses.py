"""What the ledger's accounts are used for, and when tax on sales becomes due.

The buttons on an account and on a month; each goes by the ledger's own
functions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from functools import cached_property
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import person_asking
from dotmac_kernel.booking import (
    LedgerRefusal,
    bank_ledger_account_refs,
    bound_ledger,
    card_ledger_accounts,
    role_account,
    unrevalued_accounts,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import is_absent, lacks_module, read_data
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    resolve_strict,
    upsert_by_key,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_accounting import service
from dotmac_accounting.contracts import (
    AccountingError,
    ActivateAccount,
    RetireAccount,
    SavePostingRules,
    ScheduleOutputTaxTiming,
    SetOutputTaxTimingBaseline,
    WithdrawOutputTaxTiming,
)
from dotmac_accounting.held_accounts import held_accounts, refusal
from dotmac_accounting.ledger_settings import (
    EXCHANGE_DIFFERENCE,
    OPENING_ACCOUNT,
    RETAINED_EARNINGS,
    REVALUED_ACCOUNTS,
)
from dotmac_accounting.models import (
    Account,
    FiscalPeriod,
    PostingIntakeRow,
    ReceivedTotal,
)
from dotmac_accounting.posting_catalogue import (
    WILDCARD,
    RoleCatalogue,
    RoleCatalogueRegistry,
)
from dotmac_accounting.posting_config import (
    TAX_CODE_KEY,
    save_posting_rules,
    schedule_output_tax_timing,
    set_output_tax_timing_baseline,
    withdraw_output_tax_timing,
)
from dotmac_accounting.posting_settings import (
    DOMAIN,
    OUTPUT_TAX_TIMING,
    rules_spec,
)
from dotmac_accounting.roles import DESTINATION

_ONE = {
    "opening": (OPENING_ACCOUNT, "Opening balances"),
    "retained": (RETAINED_EARNINGS, "Retained earnings"),
    "exchange": (EXCHANGE_DIFFERENCE, "Currency gains and losses"),
}


def _refuse(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _done(work: Callable[[], Any]) -> None:
    try:
        work()
    except (AccountingError, ValueError) as exc:
        raise _refuse(str(exc)) from exc


def _account(ctx: ListContext, record_id: Any) -> Account:
    row = ctx.db.get(Account, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such account.")
    return row


def _catalogues() -> RoleCatalogueRegistry | None:
    try:
        return getattr(bound_ledger(), "catalogues", None)
    except LedgerRefusal:
        return None


def _read(ctx: ListContext, spec: Any) -> Any:
    return resolve_strict(ctx.db, spec, scope=SettingScope.tenant(ctx.tenant_id))


def _without_tax() -> bool:
    """Nobody here keeps tax codes: they are known by what the senders say."""
    return is_absent("tax") or lacks_module("tax")


def _codes_said(lines: object, takes: set[str]) -> set[str]:
    """The tax codes on the lines of one total that name one of these roles. One
    kept with a word unknown here may be shaped otherwise: that part says none."""
    found: set[str] = set()
    for line in lines if isinstance(lines, list) else ():
        if not isinstance(line, list) or len(line) != 5 or line[0] not in takes:
            continue
        for pair in line[4] if isinstance(line[4], list) else ():
            if isinstance(pair, list) and len(pair) == 2 and pair[0] == TAX_CODE_KEY:
                found.add(str(pair[1]))
    return found - {""}


def _codes_received(ctx: ListContext, catalogue: RoleCatalogue) -> set[str]:
    """The tax codes that the daily totals received of this owner carry, in the
    words they are booked under here."""
    takes = {
        f"role:{role}"
        for role, spec in catalogue.roles.items()
        if TAX_CODE_KEY in spec.mapping_keys
    }
    if not takes:
        return set()
    row = ReceivedTotal
    found: set[str] = set()
    for lines, own_words in ctx.db.execute(
        select(row.message["lines"], row.tax_words).where(
            row.tenant_id == ctx.tenant_id,
            row.module == catalogue.owner,
            row.message.is_not(None),
        )
    ):
        if said := _codes_said(lines, takes):
            # registers a setting whose page only the daily totals bring: books
            # without them would not start with it
            from dotmac_accounting.total_vat import words

            mapped = words(ctx.db, ctx.tenant_id) if own_words is None else own_words
            found |= {mapped.get(code, code) for code in said}
    return found


class _TaxCodes:
    """The tax codes as this person may see them."""

    def __init__(self, ctx: ListContext) -> None:
        self.ctx = ctx

    @cached_property
    def _set(self) -> set[str]:
        """Those already set for an account: known when they were set, with Tax or
        before it came, so they must not stop another change."""
        found: set[str] = set()
        catalogues = _catalogues()
        for owner in sorted(catalogues.owners()) if catalogues else ():
            for entry in dict(_read(self.ctx, rules_spec(owner)) or {}).values():
                if isinstance(entry, dict):
                    found |= set(entry.get(TAX_CODE_KEY, ()))
        return found

    @cached_property
    def _received(self) -> set[str]:
        found: set[str] = set()
        catalogues = _catalogues()
        if catalogues is None:
            return found
        for owner in sorted(catalogues.owners()):
            found |= _codes_received(self.ctx, catalogues.get(owner))
        return found

    def is_known_tax_key(self, db: Any, tenant_id: UUID, value: str) -> bool:
        if value in self._set:
            return True
        if _without_tax():
            return value in self._received
        rows = read_data(self.ctx, "tax.code", ("code",), limit=1000)
        return any(str(row["code"]) == value for row in rows)


def use_options(ctx: ListContext) -> list[tuple[str, LocalizedText]]:
    """Each thing an account can be used for."""
    found = [
        (code, LocalizedText(f"accounting.use.{code}", label))
        for code, (_spec, label) in _ONE.items()
    ]
    found.append(
        (
            "revalued",
            LocalizedText("accounting.use.revalued", "Revalued at month end"),
        )
    )
    found.append(
        (
            "never_revalued",
            LocalizedText(
                "accounting.use.never_revalued", "Never revalued at month end"
            ),
        )
    )
    catalogues = _catalogues()
    without_tax = _without_tax()
    for owner in sorted(catalogues.owners()) if catalogues else ():
        catalogue = catalogues.get(owner)
        received = sorted(_codes_received(ctx, catalogue)) if without_tax else []
        for role, spec in sorted(catalogue.roles.items()):
            if role_account(owner, role) is not None:
                continue  # set in that module's own settings
            for key in spec.mapping_keys or ("",):
                said = f"{owner}: {role.replace('_', ' ')}"
                if key:
                    said += f" by {key.replace('_', ' ')}"
                code = f"role|{owner}|{role}|{key}"
                if key == TAX_CODE_KEY and without_tax:
                    # no list to check a typed code against: only what has come
                    found += [
                        (
                            f"{code}|{tax_code}",
                            LocalizedText("accounting.use.role", f"{said}: {tax_code}"),
                        )
                        for tax_code in received
                    ]
                    continue
                found.append((code, LocalizedText("accounting.use.role", said)))
    return found


def _mark_revaluation(
    ctx: ListContext, account: Account, *, never: bool, why: str
) -> None:
    """Revalued or never: the later word takes the other back."""
    wanted = str(account.id)
    if never:
        cards = card_ledger_accounts(ctx.db, ctx.tenant_id).values()
        if (
            account.is_cash
            or wanted in cards
            or wanted in bank_ledger_account_refs(ctx.db, ctx.tenant_id)
        ):
            raise _refuse("Cash and cards are revalued at month end.")
    elif wanted in unrevalued_accounts(ctx.db, ctx.tenant_id):
        raise _refuse("This account is cleared in another currency: not revalued.")
    said = dict(_read(ctx, REVALUED_ACCOUNTS) or {})
    add, drop = ("never", "accounts") if never else ("accounts", "never")
    held = list(said.get(add, []))
    other = list(said.get(drop, []))
    if wanted in held and wanted not in other:
        return
    said[add] = [*(x for x in held if x != wanted), wanted]
    said[drop] = [x for x in other if x != wanted]
    person = person_asking(ctx.db)
    upsert_by_key(
        ctx.db,
        DOMAIN,
        REVALUED_ACCOUNTS.key,
        said,
        tenant_id=ctx.tenant_id,
        # it silences a warning: who and why are kept with the value
        changed_by=SettingChangeContext(
            actor_party_id=UUID(person) if person else None, reason=why
        ),
    )


def use_account(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    account = _account(ctx, record_id)
    use = str(values.get("use") or "")
    why = str(values.get("why") or "").strip() or "Set on the account's page"
    if use in _ONE:
        upsert_by_key(
            ctx.db,
            DOMAIN,
            _ONE[use][0].key,
            str(account.id),
            tenant_id=ctx.tenant_id,
        )
        return
    if use in ("revalued", "never_revalued"):
        _mark_revaluation(ctx, account, never=use == "never_revalued", why=why)
        return
    catalogues = _catalogues()
    parts = use.split("|", 4)
    chosen = len(parts) == 5 and parts[3] == TAX_CODE_KEY and _without_tax()
    if (
        catalogues is None
        or not (len(parts) == 4 or chosen)
        or parts[1] not in catalogues.owners()
    ):
        raise _refuse("Choose what the account is used for.")
    _kind, owner, role, key = parts[:4]
    spec = catalogues.get(owner).roles.get(role)
    if spec is None:
        raise _refuse("Choose what the account is used for.")
    rules = deepcopy(dict(_read(ctx, rules_spec(owner)) or {}))
    if key:
        value = str(values.get("value") or "").strip()
        if chosen:
            if value and value != parts[4]:
                raise _refuse("The tax code is chosen already: leave 'Which' empty.")
            value = parts[4]
        # a bank is one bank: "any" would answer none of them
        if not value and (not spec.wildcard_allowed or key == DESTINATION):
            raise _refuse(f"Say which {key.replace('_', ' ')}.")
        if (
            key == TAX_CODE_KEY
            and _without_tax()
            and value not in _codes_received(ctx, catalogues.get(owner))
        ):
            raise _refuse(f"No daily total received here says the tax code {value}.")
        entry = rules.get(role)
        entry = entry if isinstance(entry, dict) else {}
        entry.setdefault(key, {})[value or WILDCARD] = str(account.id)
        rules[role] = entry
    else:
        rules[role] = str(account.id)
    _done(
        lambda: save_posting_rules(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SavePostingRules(owner, rules, why, person_asking(ctx.db) or ""),
            catalogues=catalogues,
            tax_keys=_TaxCodes(ctx),
            idempotency_key=str(uuid4()),
            idempotency_expires_at=None,
        )
    )


def _used(ctx: ListContext, account_id: UUID) -> bool:
    """Named by a posting rule or a ledger setting."""
    wanted = str(account_id)

    def names(entry: Any) -> bool:
        if isinstance(entry, dict):
            return any(names(value) for value in entry.values())
        if isinstance(entry, list):
            return any(names(value) for value in entry)
        return entry == wanted

    catalogues = _catalogues()
    specs = [spec for spec, _label in _ONE.values()]
    specs += [rules_spec(o) for o in (catalogues.owners() if catalogues else ())]
    # "never revalued" is not a use: it holds no account back
    revalued = (_read(ctx, REVALUED_ACCOUNTS) or {}).get("accounts", [])
    return names(revalued) or any(names(_read(ctx, spec)) for spec in specs)


def retire(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    account = _account(ctx, record_id)
    if _used(ctx, account.id):
        raise _refuse("Give what this account is used for to another one first.")
    holder = held_accounts(ctx.db, ctx.tenant_id).get(str(account.id))
    if holder is not None and holder[1]:
        raise _refuse(refusal(holder[0]))
    _done(
        lambda: service.retire_account(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            # nothing above uses it, so no module keeps open items on it
            command=RetireAccount(
                account.id,
                str(values.get("why") or ""),
                person_asking(ctx.db) or "",
                0,
            ),
            idempotency_key=str(uuid4()),
            idempotency_expires_at=None,
            changed_at=ctx.now,
        )
    )


def activate(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    account = _account(ctx, record_id)
    _done(
        lambda: service.activate_account(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=ActivateAccount(
                account.id,
                str(values.get("why") or ""),
                person_asking(ctx.db) or "",
                posting_allowed=True,
            ),
            idempotency_key=str(uuid4()),
            idempotency_expires_at=None,
            changed_at=ctx.now,
        )
    )


def count_as_cash(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    account = _account(ctx, record_id)
    try:
        service.mark_cash_account(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            account_id=account.id,
            is_cash=values.get("counts") == "yes",
        )
    except AccountingError as exc:
        raise _refuse(str(exc)) from exc


def _month(ctx: ListContext, record_id: str) -> FiscalPeriod:
    row = ctx.db.get(FiscalPeriod, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such month.")
    return row


def tax_due_from(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """When tax on a sale becomes due, from this month on."""
    month = _month(ctx, record_id)
    catalogues = _catalogues()
    if catalogues is None:
        raise _refuse("No module books on this ledger.")
    timing = str(values.get("timing") or "")
    why = str(values.get("why") or "")
    actor = person_asking(ctx.db) or ""
    nothing_taken = ctx.db.scalar(
        select(PostingIntakeRow.id)
        .where(PostingIntakeRow.tenant_id == ctx.tenant_id)
        .limit(1)
    )
    first = nothing_taken is None and not _read(ctx, OUTPUT_TAX_TIMING)
    shared: dict[str, Any] = {
        "scope": TenantScope(ctx.tenant_id),
        "catalogues": catalogues,
        "tax_keys": _TaxCodes(ctx),
        "idempotency_key": str(uuid4()),
        "idempotency_expires_at": None,
    }
    if first:
        command = SetOutputTaxTimingBaseline(((month.start_date, timing),), why, actor)
        _done(lambda: set_output_tax_timing_baseline(ctx.db, command=command, **shared))
        return
    later = ScheduleOutputTaxTiming(month.start_date, timing, why, actor)
    _done(lambda: schedule_output_tax_timing(ctx.db, command=later, **shared))


def withdraw_tax_timing(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    month = _month(ctx, record_id)
    catalogues = _catalogues()
    if catalogues is None:
        raise _refuse("No module books on this ledger.")
    command = WithdrawOutputTaxTiming(
        month.start_date, str(values.get("why") or ""), person_asking(ctx.db) or ""
    )
    _done(
        lambda: withdraw_output_tax_timing(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=command,
            catalogues=catalogues,
            tax_keys=_TaxCodes(ctx),
            idempotency_key=str(uuid4()),
            idempotency_expires_at=None,
        )
    )


__all__ = [
    "activate",
    "count_as_cash",
    "retire",
    "tax_due_from",
    "use_account",
    "use_options",
    "withdraw_tax_timing",
]
