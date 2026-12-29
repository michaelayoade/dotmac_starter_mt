"""The list of connected applications, declared once and drawn by the shared
list pages. An application that wants the pages composes ``screens.module`` in
place of ``manifest.module``.

A person adds an application and disconnects it. Nobody makes one active here:
that takes a descriptor read from the application itself
(``service.activate_binding``), and nothing reads one yet. Suspending is left
out with it, since a suspended binding returns the same way.

Seeing an application listed gives nobody any right in it (ADR-0021).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.dataset_query import asc, equals, field, query_dataset, search
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.lists import ActionRefused, FieldErrors
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.record_kind import action, form, record_kind
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from fastapi import APIRouter

from dotmac_application_directory.descriptor import (
    ApplicationDescriptor,
    DescriptorError,
)
from dotmac_application_directory.lifecycle import (
    BindingSource,
    BindingState,
    ReconciliationStatus,
)
from dotmac_application_directory.manifest import module as core
from dotmac_application_directory.models import ApplicationBinding
from dotmac_application_directory.service import (
    BindingAlreadyExists,
    attach_application,
    transition,
)

READ: Final = "application_directory.bindings.read"
MANAGE: Final = "application_directory.bindings.manage"

_ALREADY = LocalizedText(
    "application_directory.add.already", "This application is already on the list"
)
_ADDRESS = LocalizedText(
    "application_directory.add.address", "Enter a full http or https address"
)
_BLANK = LocalizedText("application_directory.add.blank", "This cannot be blank")
_ENTERED = Use.LIST | Use.CREATE


def _words(kind: str, values: Iterable[object]) -> tuple[tuple[str, LocalizedText], ...]:
    return tuple(
        (
            str(value),
            LocalizedText(
                f"application_directory.{kind}.{value}",
                str(value).replace("_", " ").capitalize(),
            ),
        )
        for value in values
    )


_BINDING = query_dataset(
    code="application_directory.binding",
    label="Connected applications",
    permission=READ,
    model=ApplicationBinding,
    organisation=ApplicationBinding.tenant_id,
    key="id",
    every_reader_sees_all=True,
    fields=(
        field("id", ApplicationBinding.id, "Id"),
        field(
            "application",
            ApplicationBinding.application_code,
            "Application",
            uses=_ENTERED | Use.SEARCH | Use.SORT,
        ),
        field(
            "instance",
            ApplicationBinding.instance_ref,
            "Instance",
            uses=_ENTERED | Use.SEARCH,
        ),
        field("address", ApplicationBinding.admin_url, "Address", uses=_ENTERED),
        field(
            "local_tenant",
            ApplicationBinding.local_tenant_ref,
            "Company reference there",
            uses=Use.CREATE,
        ),
        field(
            "audience",
            ApplicationBinding.api_audience,
            "API audience",
            uses=Use.CREATE,
        ),
        field(
            "state",
            ApplicationBinding.state,
            "State",
            label_id="application_bindings.state",
            type=ColumnType.CHOICE,
            choices=_words("state", BindingState),
            uses=Use.LIST | Use.FILTER,
        ),
        field(
            "source",
            ApplicationBinding.source,
            "Added by",
            label_id="application_bindings.source",
            type=ColumnType.CHOICE,
            choices=_words("source", BindingSource),
            uses=Use.LIST,
        ),
        field(
            "answer",
            ApplicationBinding.reconciliation_status,
            "Last answer",
            label_id="application_bindings.reconciliation_status",
            type=ColumnType.CHOICE,
            choices=_words("answer", ReconciliationStatus),
            uses=Use.LIST,
        ),
    ),
    filters=(search("q", "application", "instance"), equals("state")),
    order=(asc("application"),),
    title=("application", "instance"),
)


def _add(ctx: Any, values: Mapping[str, Any]) -> UUID:
    names = ("application", "instance", "local_tenant", "audience", "address")
    given = {name: (values.get(name) or "").strip() for name in names}
    if blank := {name: _BLANK for name, value in given.items() if not value}:
        raise FieldErrors(blank)
    try:
        described = ApplicationDescriptor(
            application_code=given["application"],
            instance_ref=given["instance"],
            local_tenant_ref=given["local_tenant"],
            admin_url=given["address"],
            api_audience=given["audience"],
            descriptor_version=1,
        )
    except DescriptorError as exc:
        # The text fields are checked above, so only the address is left.
        raise FieldErrors({"address": _ADDRESS}) from exc
    try:
        binding = attach_application(
            ctx.db,
            tenant_id=ctx.tenant_id,
            descriptor=described,
            source=BindingSource.CUSTOMER_ATTACHED,
        )
    except BindingAlreadyExists as exc:
        raise ActionRefused(_ALREADY) from exc
    return binding.id


def _disconnect(ctx: Any, binding_id: UUID, values: Mapping[str, Any]) -> None:
    transition(
        ctx.db,
        tenant_id=ctx.tenant_id,
        binding_id=binding_id,
        target=BindingState.DETACHED,
    )


def _connected(record: Mapping[str, Any]) -> bool:
    return str(record.get("state")) != BindingState.DETACHED.value


BINDING_KIND: Final = record_kind(
    _BINDING,
    name=LocalizedText("application_directory.binding", "Connected application"),
    heading=LocalizedText("application_directory.page.list", "Connected applications"),
    address="/applications",
    state=("state",),
    create=form(MANAGE, _add, refusals=(_ALREADY, _ADDRESS, _BLANK)),
    actions=(
        action(
            "disconnect",
            LocalizedText("application_directory.disconnect", "Disconnect"),
            MANAGE,
            _disconnect,
            confirm=LocalizedText(
                "application_directory.disconnect.confirm",
                "The same instance cannot be added again",
            ),
            applies_to=_connected,
            tone="negative",
        ),
    ),
)

router = APIRouter(tags=["web"])
BINDING_KIND.list_slot(router)

module = replace(
    core,
    datasets=(*core.datasets, BINDING_KIND.data),
    lists=(*core.lists, BINDING_KIND.declared.spec),
    column_catalogues=(*core.column_catalogues, BINDING_KIND.declared.catalogue),
    permissions=(
        *core.permissions,
        PermissionSpec(
            READ, "See the connected applications", default_roles=("admin",)
        ),
        PermissionSpec(
            MANAGE, "Add and disconnect applications", default_roles=("admin",)
        ),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(router,),
            navigation=(
                WebNavItem(
                    code="application_directory.applications",
                    region="primary",
                    label=None,
                    route_name=BINDING_KIND.declared.spec.route,
                    order=90,
                ),
            ),
            pages=(
                WebPage(
                    BINDING_KIND.declared.spec.route,
                    LocalizedText(
                        "application_directory.page.list", "Connected applications"
                    ),
                ),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
)

__all__ = ["BINDING_KIND", "MANAGE", "READ", "module"]
