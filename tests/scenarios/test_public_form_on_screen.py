"""A company makes its own public form on the screen: names it, adds questions,
publishes it, opens it, changes it and takes it offline. What is open never
changes under whoever is filling it in.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_forms import making
from dotmac_forms.models import Form, FormOpening
from dotmac_forms.public import sections_of
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast

_DESK = frozenset({"forms.form.read", "forms.form.change", "forms.public.open"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _asked(ctx: ListContext, held: Held, name: str) -> list[str]:
    opening = ctx.db.get(FormOpening, UUID(held.ids[name]))
    return [
        q.label
        for section in sections_of(ctx.db, ctx.tenant_id, opening.form_version_id)
        for q in section.questions
    ]


def _open(ctx: ListContext, held: Held, key: str, name: str) -> None:
    make(
        ctx,
        held,
        key,
        name,
        "form_opening",
        given={"form": held.ids["form"], "target": "", "consent_text": ""},
    )


def test_a_public_form_is_made_on_the_screen(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"

    def press(ctx: ListContext, once: str, action: str, **values: str) -> None:
        act(ctx, held, f"{key}:{once}", "form", "intake_form", action, values=values)

    with cast.staff("desk", _DESK) as ctx:
        make(
            ctx,
            held,
            f"{key}:form",
            "form",
            "intake_form",
            given={"name": f"Contact us {held.run[:8]}"},
        )
    form = UUID(held.ids["form"])
    # nothing is published or open by making it
    with cast.staff("desk", _DESK) as ctx:
        assert ctx.db.get(Form, form).published_version_id is None
    with pytest.raises(ActionRefused):
        with cast.staff("desk", _DESK) as ctx:
            carry_out(ctx, Form, "publish", form, key=f"{key}:empty")
    with cast.staff("desk", _DESK) as ctx:
        press(ctx, "q1", "add_question", label="Your name", kind="text", answers="name")
        press(
            ctx,
            "q2",
            "add_question",
            label="How urgent",
            kind="dropdown",
            choices="Today\nThis week",
        )
    with pytest.raises(ActionRefused):
        with cast.staff("desk", _DESK) as ctx:
            carry_out(
                ctx,
                Form,
                "add_question",
                form,
                key=f"{key}:no-choices",
                values={"label": "Which", "kind": "dropdown"},
            )
    with cast.staff("desk", _DESK) as ctx:
        press(ctx, "publish", "publish")
    with cast.staff("desk", _DESK) as ctx:
        _open(ctx, held, f"{key}:open", "first")
        assert _asked(ctx, held, "first") == ["Your name", "How urgent"]
    # a change waits, and a publish does not move what is open
    with cast.staff("desk", _DESK) as ctx:
        press(ctx, "q3", "add_question", label="Message", kind="long_text")
        press(ctx, "drop", "remove_question", label="how urgent")
        assert _asked(ctx, held, "first") == ["Your name", "How urgent"]
        scope = TenantScope(ctx.tenant_id)
        now = making.asks_column(ctx.db, scope, [form], None)
        then = making.asks_next_column(ctx.db, scope, [form], None)
        assert now == {form: "Your name, How urgent"}, "not what would open"
        assert then == {form: "Your name, Message"}
    # an answer is read only from a kind that can give it
    with pytest.raises(ActionRefused):
        with cast.staff("desk", _DESK) as ctx:
            carry_out(
                ctx,
                Form,
                "add_question",
                form,
                key=f"{key}:read-as",
                values={"label": "E-mail", "kind": "yes_no", "answers": "email"},
            )
    with cast.staff("desk", _DESK) as ctx:
        press(ctx, "publish-again", "publish")
    with cast.staff("desk", _DESK) as ctx:
        assert _asked(ctx, held, "first") == ["Your name", "How urgent"]
        press(ctx, "offline", "take_offline")
    with cast.staff("desk", _DESK) as ctx:
        opening = ctx.db.get(FormOpening, UUID(held.ids["first"]))
        assert opening.status == "closed"
        _open(ctx, held, f"{key}:open-again", "second")
        assert _asked(ctx, held, "second") == ["Your name", "Message"]
