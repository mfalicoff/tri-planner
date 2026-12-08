"""A rejected form shown again as the athlete left it. Pure.

The page is rendered from what is stored, then `refill` puts back what was posted: each field's value, ticks and
choices, the boxes (``<details>``) holding a change opened, and the error next to its field (or at the top of its
section when no field is known). Nothing about the page's sections is listed here, so a field added to the page is
refilled too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser

# Elements without an end tag.
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
# Inputs that hold nothing the athlete typed.
NOT_TYPED = {"hidden", "submit", "button", "image", "reset", "file", "password"}
ERROR_ID = "form-error"


@dataclass(frozen=True)
class Problem:
    """Why the form was rejected: the message, the field it is about and the section to show it in otherwise."""

    message: str
    field: str | None = None
    section: str | None = None


def refill(html: str, form_id: str, posted, problem: Problem | None = None, error_id: str = ERROR_ID) -> str:
    """`html` with the fields of the form `form_id` (inside it, or naming it with ``form=``) set to `posted`.

    `posted` is the submitted form (``getlist``). A field it lacks keeps its value, except a checkbox, which is
    unticked when unticked boxes were posted with the fields next to it (a disabled box posts nothing at all).
    `error_id` is the error's id, for a page holding the same form twice.
    """
    parser = _Refill(html, form_id, posted, problem, error_id)
    parser.feed(html)
    parser.close()
    return parser.result()


@dataclass
class _Element:
    tag: str
    attrs: list[tuple[str, str | None]]
    start: int  # where the start tag begins
    end: int  # where the start tag ends
    changed: bool = False  # a field inside changed (details)
    posted: bool = False  # a field inside, other than a checkbox, was posted (details)
    held: list = field(default_factory=list)  # checkboxes waiting for `posted` (details)
    has_error: bool = False  # the field in error is inside (details)
    slot: str | None = None  # where the error goes: "inside" (before the end tag) or "after"

    def get(self, name: str) -> str | None:
        return next((v for k, v in self.attrs if k == name), None)

    def has(self, name: str) -> bool:
        return any(k == name for k, _ in self.attrs)

    def classes(self) -> list[str]:
        return (self.get("class") or "").split()


@dataclass
class _Select:
    name: str
    values: list[str] | None  # what was posted, None when nothing was
    options: list[tuple[_Element, str]] = field(default_factory=list)  # each option and its value
    text: list[str] | None = None  # the current option's text, while it has no value attribute
    error: bool = False


class _Refill(HTMLParser):
    def __init__(self, html: str, form_id: str, posted, problem: Problem | None, error_id: str = ERROR_ID) -> None:
        super().__init__(convert_charrefs=True)
        self.error_id = error_id
        self.html = html
        self.lines = [0]
        for line in html.split("\n"):  # lines as the parser counts them
            self.lines.append(self.lines[-1] + len(line) + 1)
        self.form_id = form_id
        self.posted = posted
        self.problem = problem
        self.stack: list[_Element] = []
        self.in_form = False
        self.seen: dict[str, int] = {}  # text fields by name, for names used more than once
        self.select: _Select | None = None
        self.edits: list[tuple[int, int, str]] = []  # (start, end, text); end == start inserts
        self.placed = False  # the error is next to its field
        self.section_head: _Element | None = None  # the head of the problem's section
        self.notice_at: int | None = None  # after that head, for an error no field shows

    # Positions and edits.

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def _replace(self, el: _Element, attrs: list[tuple[str, str | None]]) -> None:
        text = "".join(f" {k}" if v is None else f' {k}="{escape(v, quote=True)}"' for k, v in attrs)
        self.edits.append((el.start, el.end, f"<{el.tag}{text}>"))

    def result(self) -> str:
        html = self.html
        if self.problem and not self.placed and self.notice_at is not None:
            notice = f'<p class="notice bad" role="alert">Not saved: {escape(self.problem.message)}</p>'
            self.edits.append((self.notice_at, self.notice_at, notice))
        # From the end, so earlier offsets hold; at one offset a replaced tag goes before an insertion.
        for start, end, text in sorted(self.edits, key=lambda e: (e[0], e[1] > e[0]), reverse=True):
            html = html[:start] + text + html[end:]
        return html

    # The parser.

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        start = self._offset()
        el = _Element(tag, list(attrs), start, start + len(self.get_starttag_text() or ""))
        if tag == "form" and el.get("id") == self.form_id:
            self.in_form = True
        parent = self.stack[-1] if self.stack else None
        if (
            self.problem
            and self.problem.section
            and self.section_head is None
            and parent is not None
            and parent.tag == "section"
            and parent.get("id") == self.problem.section
            and "card-head" in el.classes()
        ):
            self.section_head = el
        if tag == "option" and self.select is not None:
            self._end_option()
            self.select.options.append((el, el.get("value") or ""))
            self.select.text = None if el.has("value") else []
        elif tag in ("input", "select", "textarea") and (self.in_form or el.get("form") == self.form_id):
            self._field(el)
        if tag not in VOID and not self.get_starttag_text().endswith("/>"):
            self.stack.append(el)

    def handle_data(self, data: str) -> None:
        if self.select is not None and self.select.text is not None:
            self.select.text.append(data)

    def handle_endtag(self, tag: str) -> None:
        start = self._offset()
        end = self.html.index(">", start) + 1
        if tag == "form":
            self.in_form = False
        if tag in ("option", "select"):
            self._end_option()
        if tag == "select" and self.select is not None:
            self._end_select()
        if not any(el.tag == tag for el in self.stack):
            return
        while self.stack:
            el = self.stack.pop()
            self._close(el, start, end)
            if el.tag == tag:
                break

    def _close(self, el: _Element, start: int, end: int) -> None:
        if el.slot == "inside":
            self.edits.append((start, start, self._error_html()))
        elif el.slot == "after":
            self.edits.append((end, end, self._error_html()))
        if el is self.section_head:
            self.notice_at = end
        if el.tag != "details":
            return
        for box, was, now, error in el.held:
            if el.posted and self._tick(box, was, now, error):
                el.changed = True
                self._changed()  # the details around it
            elif not el.posted and error:
                self._invalid(box, box.attrs)
        if (el.changed or el.has_error) and not el.has("open"):
            self._replace(el, [*el.attrs, ("open", None)])

    # Fields.

    def _values(self, name: str) -> list[str] | None:
        if name not in self.posted:
            return None
        return [str(v) for v in self.posted.getlist(name)]

    def _details(self) -> _Element | None:
        return next((el for el in reversed(self.stack) if el.tag == "details"), None)

    def _changed(self) -> None:
        for el in self.stack:
            if el.tag == "details":
                el.changed = True

    def _field(self, el: _Element) -> None:
        name = el.get("name")
        kind = (el.get("type") or "text").lower()
        if not name or (el.tag == "input" and kind in NOT_TYPED):
            return
        values = self._values(name)
        error = bool(self.problem and self.problem.field == name and not self.placed)
        if error:
            self._place_error()
        if el.tag == "select":
            self.select = _Select(name, values, error=error)
            if values is not None:
                self._posted()
            return
        attrs = el.attrs
        if kind in ("checkbox", "radio"):
            was = el.has("checked")
            now = (el.get("value") or "on") in (values or [])
            if kind == "radio" and values is None:  # nothing posted: a disabled field
                now = was
            details = self._details()
            if kind == "checkbox" and details is not None and not details.posted:
                details.held.append((el, was, now, error))
            elif self._tick(el, was, now, error):
                self._changed()
            return
        if values is not None:
            self._posted()
            index = self.seen.get(name, 0)
            self.seen[name] = index + 1
            if index < len(values):
                if values[index] != (el.get("value") or ""):
                    self._changed()
                attrs = [(k, v) for k, v in attrs if k != "value"] + [("value", values[index])]
        if error:
            attrs = self._invalid(el, attrs, replace=False)
        if attrs is not el.attrs:
            self._replace(el, attrs)

    def _tick(self, el: _Element, was: bool, now: bool, error: bool) -> bool:
        """Ticks or unticks a checkbox or radio button; True when that changed it."""
        attrs = el.attrs
        if was != now:
            attrs = [(k, v) for k, v in attrs if k != "checked"] + ([("checked", None)] if now else [])
        if error:
            attrs = self._invalid(el, attrs, replace=False)
        if attrs is not el.attrs:
            self._replace(el, attrs)
        return was != now

    def _posted(self) -> None:
        # Checkboxes held before this field are ticked when the details closes.
        details = self._details()
        if details is not None:
            details.posted = True

    def _end_option(self) -> None:
        """An option without a value attribute takes its text as its value."""
        s = self.select
        if s is None or not s.options or s.text is None:
            return
        el, _ = s.options[-1]
        s.options[-1] = (el, "".join(s.text).strip())
        s.text = None

    def _end_select(self) -> None:
        s, self.select = self.select, None
        if s is None or not s.options:
            return
        was = [v for el, v in s.options if el.has("selected")] or [s.options[0][1]]
        if s.values is not None and set(was) != set(s.values) & {v for _, v in s.options}:
            self._changed()
            for el, value in s.options:
                on = value in s.values
                if on != (el.has("selected")):
                    attrs = [(k, v) for k, v in el.attrs if k != "selected"] + ([("selected", None)] if on else [])
                    self._replace(el, attrs)
        if s.error:
            select = next(el for el in reversed(self.stack) if el.tag == "select")
            self._invalid(select, select.attrs)

    # The error.

    def _invalid(self, el: _Element, attrs, replace: bool = True):
        classes = el.classes()
        attrs = [(k, v) for k, v in attrs if k not in ("class", "aria-invalid", "autofocus")]
        if classes or el.tag in ("input", "select"):
            attrs.append(("class", " ".join([*classes, "invalid"])))
        described = " ".join(filter(None, [el.get("aria-describedby"), self.error_id]))
        attrs = [(k, v) for k, v in attrs if k != "aria-describedby"]
        attrs += [("aria-invalid", "true"), ("aria-describedby", described), ("autofocus", None)]
        if replace:
            self._replace(el, attrs)
        return attrs

    def _place_error(self) -> None:
        self.placed = True
        for el in self.stack:
            if el.tag == "details":
                el.has_error = True
        # Under the field's own block: the end of its .field, or after its row; else inside its cell or label.
        for el in reversed(self.stack):
            classes = set(el.classes())
            if "field" in classes:
                el.slot = "inside"
                return
            if {"win-row", "row", "switch-row"} & classes:
                el.slot = "after"
                return
            if "we-win" in classes:  # a window in the Week page's day editor
                el.slot = "inside"
                return
        for el in reversed(self.stack):
            if el.tag in ("td", "label"):
                el.slot = "inside"
                return
        for el in reversed(self.stack):  # else at the end of its form
            if el.tag == "form":
                el.slot = "inside"
                return

    def _error_html(self) -> str:
        message = escape(self.problem.message if self.problem else "")
        return f'<span class="error" id="{self.error_id}"><i class="i i-alert" aria-hidden="true"></i>{message}</span>'


def quoted_field(message: str, posted, names) -> str | None:
    """Of `names` (latest first), the field whose value the message quotes, as in "25:00 is not a time of day"."""
    for name in names:
        for value in posted.getlist(name) if name in posted else []:
            value = str(value).strip()
            if len(value) > 1 and re.search(rf"(?<![\w:.]){re.escape(value)}(?![\w:])", message):
                return name
    return None
