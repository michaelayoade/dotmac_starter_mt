"""What one of a page's forms would send when its button is pressed.

``pressed(html, path, action, fields)`` reads the forms of a drawn page as a
browser does and gives the request. Whatever a person at that page could not do
is refused (``Refused``): a form the page doesn't draw, or more than one; a
field the form doesn't have, or that is locked; an option that isn't offered; a
needed box left empty; a form without a button; a value longer than its box; a
hidden value changed. A hidden box takes a value only where it is drawn empty
with the sign one of the product's scripts looks for (a link's token, the code
of an opening page, a position: numbers only). A link's script also switches the
form's first button on. Forms or buttons no drawn value tells apart are told
apart by the button's words (``pressing``), as a person tells them. No script is
run and no file is sent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

#: Inputs that are no box a person fills.
_NOT_BOXES = frozenset({"button", "reset", "image"})
_TICKS = frozenset({"checkbox", "radio"})
_PLACE = frozenset({"latitude", "longitude", "accuracy"})
_HERE = frozenset({"here.latitude", "here.longitude"})
_NUMBER = re.compile(r"-?\d+(\.\d+)?")


class Refused(AssertionError):
    """A person at this page could not send this."""


@dataclass
class Box:
    name: str
    kind: str
    value: str = ""
    ticked: bool = False
    needed: bool = False
    longest: int | None = None
    off: bool = False
    fixed: bool = False
    several: bool = False
    ident: str = ""
    #: Marked for the script that reads a link's token into it.
    token: bool = False
    #: A choice list's offered values and the chosen ones.
    options: list[str] = field(default_factory=list)
    chosen: list[str] = field(default_factory=list)


@dataclass
class Button:
    name: str
    value: str
    action: str | None = None
    off: bool = False
    words: str = ""


def led_to(page: str, said: str | None) -> str:
    """Where a form leads from this page: a path on the page's own host, the
    whole address elsewhere."""
    here = urlsplit(page)
    if not said:
        return here.path
    there = urlsplit(urljoin(page, said))
    if (there.scheme, there.netloc) != (here.scheme, here.netloc):
        return there.geturl()
    return there.path + (f"?{there.query}" if there.query else "")


@dataclass
class Form:
    action: str
    method: str
    multipart: bool = False
    ident: str = ""
    #: Marked for a script that reads where the person is.
    asks_place: bool = False
    here: bool = False
    boxes: list[Box] = field(default_factory=list)
    buttons: list[Button] = field(default_factory=list)

    def goes_to(self, action: str, path: str) -> bool:
        own = [led_to(path, self.action)]
        own += [led_to(path, b.action) for b in self.buttons if b.action and not b.off]
        return self.method == "post" and action in own


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[Form] = []
        self.named: dict[str, Form] = {}
        #: Parts that say their form by id, placed once every form is read.
        self.outside: list[tuple[str, Box | Button]] = []
        self.form: Form | None = None
        self.select: Box | None = None
        self.option: tuple[str | None, bool, bool] | None = None
        self.textarea: Box | None = None
        self.button: tuple[Button, list[str]] | None = None
        self.text: list[str] = []
        self.fieldsets: list[bool] = []
        self.inert = 0

    def place(self, part: Box | Button, said: str | None) -> None:
        if said:
            self.outside.append((said, part))
        elif self.form is not None:
            held = self.form.boxes if isinstance(part, Box) else self.form.buttons
            held.append(part)  # type: ignore[arg-type]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        said = {name: value or "" for name, value in attrs}
        if tag == "template":
            self.inert += 1
        if self.inert:
            return
        off = "disabled" in said or any(self.fieldsets)
        if "data-here" in said and self.form is not None:
            self.form.here = True
        if tag == "form":
            self.form = Form(
                action=said.get("action", ""),
                method=said.get("method", "get").lower(),
                multipart=said.get("enctype") == "multipart/form-data",
                ident=said.get("id", ""),
                asks_place="data-ask-position" in said or "data-ask-place" in said,
            )
            self.forms.append(self.form)
            if said.get("id"):
                self.named[said["id"]] = self.form
        elif tag == "fieldset":
            self.fieldsets.append("disabled" in said)
        elif tag == "input":
            kind = said.get("type", "text").lower() or "text"
            if kind == "submit":
                self.place(
                    Button(
                        said.get("name", ""),
                        said.get("value", ""),
                        said.get("formaction"),
                        off,
                        said.get("value", ""),
                    ),
                    said.get("form"),
                )
            elif kind not in _NOT_BOXES and said.get("name"):
                longest = said.get("maxlength", "")
                self.place(
                    Box(
                        said["name"],
                        kind,
                        said.get("value", "on" if kind in _TICKS else ""),
                        ticked="checked" in said,
                        needed="required" in said,
                        longest=int(longest) if longest.isdigit() else None,
                        off=off,
                        fixed="readonly" in said,
                        ident=said.get("id", ""),
                        token="data-link-token" in said,
                    ),
                    said.get("form"),
                )
        elif tag == "button" and said.get("type", "submit").lower() == "submit":
            button = Button(
                said.get("name", ""),
                said.get("value", ""),
                said.get("formaction"),
                off,
            )
            self.button = (button, [])
            self.place(button, said.get("form"))
        elif tag == "select":
            self.select = Box(
                said.get("name", ""),
                "select",
                needed="required" in said,
                off=off,
                several="multiple" in said,
            )
            if self.select.name:
                self.place(self.select, said.get("form"))
        elif tag == "option" and self.select is not None:
            self._option_ends()
            value = said.get("value") if "value" in said else None
            self.option = (value, "selected" in said, "disabled" in said)
            self.text = []
        elif tag == "textarea":
            longest = said.get("maxlength", "")
            self.textarea = Box(
                said.get("name", ""),
                "textarea",
                needed="required" in said,
                longest=int(longest) if longest.isdigit() else None,
                off=off,
                fixed="readonly" in said,
            )
            self.text = []
            if self.textarea.name:
                self.place(self.textarea, said.get("form"))

    def _option_ends(self) -> None:
        if self.option is None or self.select is None:
            return
        value, selected, off = self.option
        if value is None:
            value = " ".join("".join(self.text).split())
        if not off:
            self.select.options.append(value)
        if selected:
            self.select.chosen.append(value)
        self.option = None

    def handle_data(self, data: str) -> None:
        if self.button is not None:
            self.button[1].append(data)
        if self.option is not None or self.textarea is not None:
            self.text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "template":
            self.inert = max(0, self.inert - 1)
        if self.inert:
            return
        if tag == "button" and self.button is not None:
            button, words = self.button
            button.words = " ".join("".join(words).split())
            self.button = None
        elif tag == "form":
            self.form = None
        elif tag == "fieldset" and self.fieldsets:
            self.fieldsets.pop()
        elif tag == "option":
            self._option_ends()
        elif tag == "select" and self.select is not None:
            self._option_ends()
            box = self.select
            if not box.chosen and not box.several and box.options:
                box.chosen = box.options[:1]
            self.select = None
        elif tag == "textarea" and self.textarea is not None:
            self.textarea.value = "".join(self.text).removeprefix("\n")
            self.textarea = None


def forms_of(page: str) -> list[Form]:
    reader = _Reader()
    reader.feed(page)
    reader.close()
    for said, part in reader.outside:
        if form := reader.named.get(said):
            held = form.boxes if isinstance(part, Box) else form.buttons
            held.append(part)  # type: ignore[arg-type]
    return reader.forms


def _marks(form: Form, name: str, value: str) -> bool:
    """A drawn value that tells this form apart: a button, a filled hidden box."""
    return any((b.name, b.value) == (name, value) for b in form.buttons) or any(
        (b.kind, b.name, b.value) == ("hidden", name, value) and value
        for b in form.boxes
    )


def _one(
    forms: list[Form], action: str, path: str, fields: dict, pressing: str
) -> Form:
    held = [f for f in forms if f.goes_to(action, path)]
    if not held:
        raise Refused(f"no form on the page posts to {action}")
    if pressing:
        held = [f for f in held if any(b.words == pressing for b in f.buttons)]
        if not held:
            raise Refused(f"no button reads {pressing!r}")
    for name, value in fields.items():
        if isinstance(value, str) and any(_marks(f, name, value) for f in held):
            held = [f for f in held if _marks(f, name, value)]
    if len(held) != 1:
        raise Refused(f"{len(held)} forms post to {action}: say which")
    return held[0]


def _script_fills(form: Form, box: Box, said: list[str]) -> bool:
    """Whether a script of the product puts ``said`` into this hidden box."""
    if box.token or box.ident == "link":
        return True
    if form.ident == "opening" and box.name == "code":
        return True
    placed = (form.asks_place and box.name in _PLACE) or (
        form.here and box.name in _HERE
    )
    return placed and all(_NUMBER.fullmatch(value) for value in said)


def _button(form: Form, fields: dict, pressing: str) -> Button | None:
    """The button that is pressed; its name leaves ``fields``."""
    if not form.buttons:
        raise Refused("the form has no button")
    live = [b for b in form.buttons if not b.off]
    # the link's script switches the FIRST button on, for a token it could read
    first = form.buttons[0]
    if first.off and any(
        b.token and b.kind == "hidden" and not b.value and fields.get(b.name)
        for b in form.boxes
    ):
        live.insert(0, first)
    if pressing:
        live = [b for b in live if b.words == pressing]
        if len(live) != 1:
            raise Refused(f"no one live button reads {pressing!r}")
        return live[0]
    named = {b.name for b in form.buttons if b.name}
    asked = [n for n in fields if n in named]
    if asked:
        found = [b for b in live if (b.name, b.value) == (asked[0], fields[asked[0]])]
        if len(asked) > 1 or not found:
            raise Refused(f"no button says {asked[0]}={fields[asked[0]]!r}")
        fields.pop(asked[0])
        return found[0]
    if not live:
        raise Refused("the form's button is switched off")
    if len(live) == 1:
        return live[0]
    unnamed = [b for b in live if not b.name]
    if live and not unnamed:
        raise Refused(f"say which button: {', '.join(b.value for b in live)}")
    return unnamed[0] if unnamed else None


def _values(form: Form, box_name: str, boxes: list[Box], given: object) -> list[str]:
    """What goes along for one name, the walk's words over what is drawn."""
    live = [b for b in boxes if not b.off]
    filled = [b for b in live if b.kind != "hidden"]
    if given is None:
        if not filled:
            return [b.value for b in live]
        out: list[str] = []
        for box in live:
            if box.kind == "hidden" or box.kind not in _TICKS | {"select", "file"}:
                out.append(box.value)
            elif box.kind in _TICKS:
                out += [box.value] if box.ticked else []
            elif box.kind == "select":
                out += box.chosen
            else:
                out.append("")
        return out
    said = list(given) if isinstance(given, list | tuple) else [str(given)]
    if not live:
        raise Refused(f"{box_name} is switched off")
    if not filled:
        drawn = [b.value for b in live]
        if said != drawn and (any(drawn) or not _script_fills(form, live[0], said)):
            raise Refused(f"{box_name} is hidden: its value can't be changed")
        return said
    box = filled[0]
    if box.kind == "file":
        raise Refused(f"{box_name}: no file is sent")
    if box.fixed:
        raise Refused(f"{box_name} is read-only")
    if box.kind in _TICKS:
        offered = [b.value for b in filled]
        kept = [v for v in said if v != ""]
        if extra := [v for v in kept if v not in offered]:
            raise Refused(f"{box_name}: {extra[0]!r} is not offered")
        if box.kind == "radio" and len(kept) > 1:
            raise Refused(f"{box_name}: one choice")
        # a hidden box of the same name is sent before the tick
        return [b.value for b in live if b.kind == "hidden"] + kept
    if box.kind == "select":
        if extra := [v for v in said if v not in box.options]:
            raise Refused(f"{box_name}: {extra[0]!r} is not offered")
        if len(said) > 1 and not box.several:
            raise Refused(f"{box_name}: one choice")
        return said
    if len(said) != len(filled):
        raise Refused(f"{box_name}: {len(filled)} boxes, {len(said)} values")
    for one, value in zip(filled, said, strict=True):
        if one.longest is not None and len(value) > one.longest:
            raise Refused(f"{box_name}: longer than the box")
    return said


def _needed(boxes: list[Box], values: list[str]) -> bool:
    """Whether a needed box of this name is left empty."""
    live = [b for b in boxes if not b.off and b.kind != "hidden"]
    if not any(b.needed for b in live):
        return False
    return not any(values)


class Chosen(NamedTuple):
    """A file the walk chose for a file box."""

    name: str
    content: bytes


def pressed(
    page: str,
    path: str,
    action: str,
    fields: dict[str, object],
    pressing: str = "",
) -> tuple[str, dict[str, object], dict[str, tuple[str, bytes, str]]]:
    """``(address, data, files)`` of pressing that form's button on ``page``."""
    given = dict(fields)
    form = _one(forms_of(page), action, path, given, pressing)
    button = _button(form, given, pressing)
    target = led_to(path, button.action if button and button.action else form.action)
    if target != action:
        raise Refused(f"that button posts to {target}")
    boxes: dict[str, list[Box]] = {}
    for box in form.boxes:
        boxes.setdefault(box.name, []).append(box)
    if extra := sorted(set(given) - set(boxes)):
        raise Refused(f"the form has no {', '.join(extra)}")
    data: dict[str, object] = {}
    files: dict[str, tuple[str, bytes, str]] = {}
    for name, held in boxes.items():
        chosen = given.get(name)
        if isinstance(chosen, Chosen):
            if not form.multipart or not any(
                b.kind == "file" and not b.off for b in held
            ):
                raise Refused(f"{name}: no file can be chosen")
            files[name] = (chosen.name, chosen.content, "text/csv")
            continue
        values = _values(form, name, held, given.get(name))
        if any(b.needed and not b.off for b in held if b.kind == "file"):
            raise Refused(f"{name} is needed and no file is sent")
        if name not in given and any(b.kind == "file" for b in held):
            if form.multipart:
                files[name] = ("", b"", "application/octet-stream")
                continue
        if _needed(held, values) and not any(b.kind == "file" for b in held):
            raise Refused(f"{name} is needed and left empty")
        if values:
            data[name] = values[0] if len(values) == 1 else values
    if button is not None and button.name:
        data[button.name] = button.value
    return target, data, files
