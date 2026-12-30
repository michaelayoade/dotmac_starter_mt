"""``dotmac_kernel.testing.stand_ins``: the case's body, the real signature."""

from __future__ import annotations

import pytest
from dotmac_kernel.testing.stand_ins import CalledWrongly, stand_in


class Till:
    def take(self, amount: int, *, reference: str) -> str:
        return f"{reference}:{amount}"


def test_the_case_answers_a_call_the_real_one_takes() -> None:
    till = Till()
    taken = stand_in(till.take, lambda *a, **k: (a, k))
    assert taken(5, reference="r") == ((5,), {"reference": "r"})


def test_a_method_read_from_its_class_takes_self() -> None:
    taken = stand_in(Till.take, lambda *a, **k: len(a))
    assert taken(Till(), 5, reference="r") == 2


@pytest.mark.parametrize(
    ("args", "kwargs"),
    [
        ((), {"reference": "r"}),
        ((5,), {}),
        ((5, "r"), {}),
        ((5,), {"reference": "r", "note": "n"}),
    ],
)
def test_a_call_the_real_one_refuses_is_refused(
    args: tuple[object, ...], kwargs: dict[str, object]
) -> None:
    taken = stand_in(Till().take, lambda *a, **k: None)
    with pytest.raises(CalledWrongly, match="take"):
        taken(*args, **kwargs)


def test_the_product_cannot_swallow_the_refusal() -> None:
    taken = stand_in(Till().take, lambda *a, **k: None)

    def product() -> None:
        try:
            taken()
        except Exception:  # noqa: S110 - as product code does
            pass

    with pytest.raises(CalledWrongly, match="take"):
        product()
