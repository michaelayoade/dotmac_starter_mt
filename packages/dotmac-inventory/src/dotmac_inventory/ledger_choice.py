"""Who may name a ledger account, and what a change of account leaves behind.

Filling in or changing an account needs the accounting right to say which
account is used for what, on every road, wherever accounting is there.

Stock value stays on the account it was booked on. So where a change would have
the pieces leave from another one (a group's account, the group a group belongs
to, an item's own account or its group) it is made by an action that first says
how much stays: nothing is booked, the accountant moves it with a journal. A
form or a file that would do the same is refused.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.contributions import Partner, active_contributions
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.display import company_currency
from dotmac_kernel.list_of import dataset_for
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FieldErrors,
    ListContext,
    Worked,
)
from dotmac_kernel.record_kind import Action, action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inventory.accounts import (
    GROUPED,
    NAMES_POINT,
    _applied,
    company_accounts,
    groups_of,
)
from dotmac_inventory.models import Item, ItemCategory, StockBalance

#: Accounting's "which account is used for what".
RIGHT: Final = "accounting.settings.manage"


def _question(field: str) -> str:
    """An action's question may not be named like the field it fills."""
    return field.removesuffix("_account")


def _said(name: str, words: str) -> LocalizedText:
    return LocalizedText(f"inventory.{name}", words)


NEEDS_RIGHT: Final = _said(
    "account_needs_right",
    "Choosing a ledger account also needs the accounting right for it",
)
HOLDS_STOCK: Final = _said(
    "account_group_holds_stock",
    "This group holds stock: use Choose ledger accounts, which says what stays",
)
GROUP_MOVES: Final = _said(
    "account_group_move_holds_stock",
    "Stock would leave from another account: use Move under another group",
)
ITEM_MOVES: Final = _said(
    "account_item_move_holds_stock",
    "Stock would leave from another account: use Move group or stock account",
)
CIRCLE: Final = _said(
    "account_group_circle", "A group cannot be under itself or a group of its own"
)
GONE: Final = _said("account_group_gone", "The item group is not there")
GONE_ITEM: Final = _said("account_item_gone", "The item is not there")
REFUSALS: Final = (NEEDS_RIGHT, HOLDS_STOCK, GROUP_MOVES)
ITEM_REFUSALS: Final = (NEEDS_RIGHT, ITEM_MOVES)


def _accounting_here(ctx: ListContext) -> bool:
    try:
        dataset_for(ctx, "accounting.account")
    except QueryRefused:
        return False
    return True


def _may(ctx: ListContext) -> bool:
    return _accounting_here(ctx) and ctx.can(RIGHT)


#: What the item and the groups it books by would be after the change.
Then = Callable[[Any, list[Any]], tuple[Any, list[Any]]]


def _stays(
    db: Session, tenant_id: UUID, then: Then, only: UUID | None = None
) -> dict[str, tuple[int, Decimal]]:
    """Old account -> (items, value) of the stock that would now be booked on
    another account than the one it was taken in on."""
    company = company_accounts(db, tenant_id)
    if company is not None and not company.books:
        return {}
    values = {
        item_id: value
        for item_id, value in db.execute(
            select(StockBalance.item_id, func.sum(StockBalance.total_value))
            .where(StockBalance.tenant_id == tenant_id)
            .group_by(StockBalance.item_id)
        )
        if value and (only is None or item_id == only)
    }
    items = db.scalars(
        select(Item).where(Item.tenant_id == tenant_id, Item.id.in_(list(values)))
    )
    found: dict[str, tuple[int, Decimal]] = {}
    for item in items:
        groups = groups_of(db, tenant_id, item.category_id)
        old = _applied("stock_account", item, groups, company).account
        later, above = then(item, groups)
        if not old or _applied("stock_account", later, above, company).account == old:
            continue
        count, value = found.get(old, (0, Decimal(0)))
        found[old] = (count + 1, value + Decimal(values[item.id]))
    return found


def _group_account(group_id: UUID, account: str | None) -> Then:
    def then(item: Any, groups: list[Any]) -> tuple[Any, list[Any]]:
        return item, [
            SimpleNamespace(name=g.name, stock_account=account)
            if g.id == group_id
            else g
            for g in groups
        ]

    return then


def _group_under(
    db: Session, tenant_id: UUID, group_id: UUID, parent: UUID | None
) -> Then:
    above = groups_of(db, tenant_id, parent)

    def then(item: Any, groups: list[Any]) -> tuple[Any, list[Any]]:
        for position, group in enumerate(groups):
            if group.id == group_id:
                return item, [*groups[: position + 1], *above]
        return item, groups

    return then


def _item_as(
    db: Session, tenant_id: UUID, category_id: UUID | None, account: str | None
) -> Then:
    later = SimpleNamespace(stock_account=account)
    above = groups_of(db, tenant_id, category_id)

    def then(item: Any, groups: list[Any]) -> tuple[Any, list[Any]]:
        return later, above

    return then


def _id(value: Any) -> UUID | None:
    return UUID(str(value)) if value else None


def guarded(
    model: type, names: tuple[str, ...]
) -> Callable[[ListContext, UUID, Mapping[str, Any]], None]:
    """The record's own check: forms, the API and file imports ask it."""

    def check(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row: Any = ctx.db.get(model, record_id)
        if row is not None and row.tenant_id != ctx.tenant_id:
            row = None

        def differs(name: str) -> bool:
            return name in values and str(values[name] or "") != str(
                getattr(row, name, None) or ""
            )

        changed = [name for name in names if differs(name)]
        if not _accounting_here(ctx):
            return
        if changed and not ctx.can(RIGHT):
            raise FieldErrors(dict.fromkeys(changed, NEEDS_RIGHT))
        if row is None:
            return
        db, tenant_id = ctx.db, ctx.tenant_id
        if model is ItemCategory:
            if differs("stock_account"):
                given = str(values["stock_account"] or "") or None
                if _stays(db, tenant_id, _group_account(row.id, given)):
                    raise FieldErrors({"stock_account": HOLDS_STOCK})
            if differs("parent"):
                under = _group_under(db, tenant_id, row.id, _id(values["parent"]))
                if _stays(db, tenant_id, under):
                    raise FieldErrors({"parent": GROUP_MOVES})
        elif model is Item:
            moved = [x for x in ("category_id", "stock_account") if differs(x)]
            if not moved:
                return
            category = values.get("category_id", row.category_id)
            account = values.get("stock_account", row.stock_account)
            then = _item_as(db, tenant_id, _id(category), str(account or "") or None)
            if _stays(db, tenant_id, then, row.id):
                raise FieldErrors(dict.fromkeys(moved, ITEM_MOVES))

    return check


def _group(ctx: ListContext, record_id: Any, *, lock: bool = False) -> Any:
    group = ctx.db.get(ItemCategory, UUID(str(record_id)), with_for_update=lock)
    if group is None or group.tenant_id != ctx.tenant_id:
        raise ActionRefused(GONE)
    return group


def _choices(ctx: ListContext) -> list[tuple[str, LocalizedText]]:
    named = {
        value
        for row in ctx.db.execute(
            select(*(getattr(ItemCategory, field) for field, _ in GROUPED)).where(
                ItemCategory.tenant_id == ctx.tenant_id
            )
        )
        for value in row
        if value
    }
    named.update(
        ctx.db.scalars(
            select(Item.stock_account)
            .where(Item.tenant_id == ctx.tenant_id, Item.stock_account.is_not(None))
            .distinct()
        )
    )
    for one in active_contributions(NAMES_POINT):
        assert isinstance(one, Partner)
        return [
            (key, _said("account_choice", words))
            for key, words in one.target.choices(ctx.db, ctx.tenant_id, named)
        ]
    return []


def _opening(ctx: ListContext, record_id: Any) -> dict[str, str]:
    group = _group(ctx, record_id)
    return {_question(field): str(getattr(group, field) or "") for field, _ in GROUPED}


def _table(ctx: ListContext, stays: dict[str, tuple[int, Decimal]]) -> Worked:
    """Shown before the press: what stays on which old account."""
    names = {key: word.default for key, word in _choices(ctx)}
    total = sum((v for _, v in stays.values()), Decimal(0))
    code = company_currency(ctx.db, ctx.tenant_id)
    return Worked(
        columns=("Old account", "Items with stock", "Value that stays on it"),
        rows=tuple(
            (names.get(old, old), str(count), str(value.quantize(Decimal("0.01"))))
            for old, (count, value) in sorted(stays.items())
        ),
        totals=((f"Value that stays {code}", total),) if stays else (),
    )


def _works(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    group = _group(ctx, record_id)
    given = str(values.get("stock") or "") or None
    return _table(ctx, _stays(ctx.db, ctx.tenant_id, _group_account(group.id, given)))


def _choose(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    if not _may(ctx):
        raise ActionRefused(NEEDS_RIGHT)
    group = _group(ctx, record_id, lock=True)
    confirm_worked()
    names = {key: word.default for key, word in _choices(ctx)}
    chosen: dict[str, Any] = {}
    for field, _ in GROUPED:
        given = str(values.get(_question(field)) or "") or None
        chosen[field] = UUID(given) if given else None
        chosen[f"{field}_name"] = names[given][:200] if given else None
    write_fields(ItemCategory, group, chosen)
    ctx.db.flush()


CHOOSE_ACCOUNTS: Final[Action] = action(
    "accounts",
    _said("choose_accounts", "Choose ledger accounts"),
    "inventory.item_category.change",
    _choose,
    ask=tuple(
        ActionField(
            _question(field),
            _said(f"group_{field}", f"{label} (empty: from above)"),
            kind="select",
            options=_choices,
        )
        for field, label in GROUPED
    ),
    now=_opening,
    works_out=_works,
    confirm=_said(
        "choose_accounts_confirm",
        "Use these accounts? Stock already held stays on the account it was "
        "booked on: nothing moves by itself, the accountant moves it with an "
        "ordinary journal.",
    ),
    refusals=(NEEDS_RIGHT, GONE),
    when=_may,
)


def _groups(ctx: ListContext) -> list[tuple[str, LocalizedText]]:
    return [
        (str(key), _said("group_choice", f"{code} {name}"))
        for key, code, name in ctx.db.execute(
            select(ItemCategory.id, ItemCategory.code, ItemCategory.name)
            .where(ItemCategory.tenant_id == ctx.tenant_id)
            .order_by(ItemCategory.code)
        )
    ]


def _under_now(ctx: ListContext, record_id: Any) -> dict[str, str]:
    return {"under": str(_group(ctx, record_id).parent or "")}


def _under_works(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    group = _group(ctx, record_id)
    then = _group_under(ctx.db, ctx.tenant_id, group.id, _id(values.get("under")))
    return _table(ctx, _stays(ctx.db, ctx.tenant_id, then))


def _move_group(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    group = _group(ctx, record_id, lock=True)
    parent = _id(values.get("under"))
    if any(x.id == group.id for x in groups_of(ctx.db, ctx.tenant_id, parent)):
        raise ActionRefused(CIRCLE)
    confirm_worked()
    group.parent = parent
    ctx.db.flush()


def _item(ctx: ListContext, record_id: Any, *, lock: bool = False) -> Any:
    item = ctx.db.get(Item, UUID(str(record_id)), with_for_update=lock)
    if item is None or item.tenant_id != ctx.tenant_id:
        raise ActionRefused(GONE_ITEM)
    return item


def _item_now(ctx: ListContext, record_id: Any) -> dict[str, str]:
    item = _item(ctx, record_id)
    return {
        "group": str(item.category_id or ""),
        "stock": str(item.stock_account or ""),
    }


def _item_works(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    item = _item(ctx, record_id)
    then = _item_as(
        ctx.db,
        ctx.tenant_id,
        _id(values.get("group")),
        str(values.get("stock") or "") or None,
    )
    return _table(ctx, _stays(ctx.db, ctx.tenant_id, then, item.id))


def _move_item(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> None:
    item = _item(ctx, record_id, lock=True)
    account = str(values.get("stock") or "") or None
    if account != (item.stock_account or None) and not ctx.can(RIGHT):
        raise ActionRefused(NEEDS_RIGHT)
    confirm_worked()
    item.category_id = _id(values.get("group"))
    item.stock_account = account
    ctx.db.flush()


_STAYS_CONFIRM: Final = (
    "Stock already held stays on the account it was booked on: nothing moves "
    "by itself, the accountant moves it with an ordinary journal."
)

MOVE_GROUP: Final[Action] = action(
    "move",
    _said("move_group", "Move under another group"),
    "inventory.item_category.change",
    _move_group,
    ask=(
        ActionField(
            "under",
            _said("group_under", "Belongs to (empty: at the top)"),
            kind="select",
            options=_groups,
        ),
    ),
    now=_under_now,
    works_out=_under_works,
    confirm=_said("move_group_confirm", f"Move this group? {_STAYS_CONFIRM}"),
    refusals=(CIRCLE, GONE),
    when=_accounting_here,
)

MOVE_ITEM: Final[Action] = action(
    "move",
    _said("move_item", "Move group or stock account"),
    "inventory.item.change",
    _move_item,
    ask=(
        ActionField(
            "group",
            _said("item_group", "Category"),
            kind="select",
            options=_groups,
        ),
        ActionField(
            "stock",
            _said("item_stock_account", "Own stock account (empty: from above)"),
            kind="select",
            options=_choices,
        ),
    ),
    now=_item_now,
    works_out=_item_works,
    confirm=_said("move_item_confirm", f"Move this item? {_STAYS_CONFIRM}"),
    refusals=(NEEDS_RIGHT, GONE_ITEM),
    when=_accounting_here,
)

__all__ = [
    "CHOOSE_ACCOUNTS",
    "ITEM_REFUSALS",
    "MOVE_GROUP",
    "MOVE_ITEM",
    "REFUSALS",
    "RIGHT",
    "guarded",
]
