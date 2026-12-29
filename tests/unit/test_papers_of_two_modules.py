"""Two modules may each declare a paper: every word of a paper has one owner."""

from types import SimpleNamespace

from dotmac_kernel.doctype_resource import Paper, _paper_action
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import WordingRegistry


def _module(name: str) -> SimpleNamespace:
    paper = Paper(
        "download",
        LocalizedText(f"{name}.download", "Download PDF"),
        f"{name}.issue",
        lambda ctx, record_id: None,  # type: ignore[arg-type,return-value]
        applies_to=lambda row: True,
    )
    listed = SimpleNamespace(
        code=f"{name}.list",
        title=LocalizedText(f"{name}.title", name),
        filters=(),
        tabs=(),
        cards=(),
        actions=(_paper_action(paper),),
    )
    return SimpleNamespace(name=name, lists=(listed,))


def test_two_modules_with_papers_compose() -> None:
    registry = WordingRegistry.from_manifests(
        (_module("billing"), _module("people"))  # type: ignore[arg-type]
    )
    for name in ("billing", "people"):
        assert registry.word(f"{name}.download.take", None) == "Take a copy?"
        assert registry.word(f"{name}.download.none", None)
