"""Reading a posted form: dates, numbers and clocks, and a rejected save that knows its section and field."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, time

from pydantic import ValidationError

from ..core.settings import (
    FieldError,
    parse_clock,
)
from ..sources.geocoding import GeocodingError
from . import (
    form_refill,
)
from .words import error_message


def read_date(form, name: str) -> date | None:
    text = str(form.get(name) or "").strip()
    try:
        return date.fromisoformat(text) if text else None
    except ValueError as e:
        raise FieldError(f"{text} is not a date.", name) from e


def read_number(
    form, name: str, default: float | None = None, what: str = "a number", setting: str | None = None
) -> float:
    """The field `name` as a number; empty gives `default`, or is refused without one. With `setting`
    ("Settings.body_weight_kg"), the refusal names it and its range."""
    text = str(form.get(name) or "").strip()
    if not text and default is not None:
        return default
    try:
        return float(text.replace(",", "."))
    except ValueError as e:
        if setting:
            raise FieldError(form_refill.not_a_number(setting), name) from e
        raise FieldError(f"{text} is not {what}." if text else f"Give {what} here.", name) from e


def read_whole(form, name: str, default: int | None = None, setting: str | None = None) -> int:
    """The field `name` as a whole number; empty gives `default`, or is refused without one. With `setting`, the
    refusal names it and its range."""
    text = str(form.get(name) or "").strip()
    if not text and default is not None:
        return default
    try:
        return int(text)
    except ValueError as e:
        if setting:
            raise FieldError(form_refill.not_a_number(setting, whole=True), name) from e
        raise FieldError(f"{text} is not a whole number." if text else "Give a whole number here.", name) from e


class Rejected(ValueError):
    """A Settings save that was refused: the message, the section of the page it concerns and, when known, the
    field (Settings shows the message next to it)."""

    def __init__(self, message: str, section: str | None, field: str | None) -> None:
        super().__init__(message)
        self.section = section
        self.field = field

    def problem(self) -> form_refill.Problem:
        return form_refill.Problem(str(self), self.field, self.section)


class ReadForm:
    """The posted form, noting the fields read in each section of the page, to tell which one an error is about."""

    def __init__(self, form) -> None:
        self.form = form
        self.read: list[str] = []

    def _note(self, name: str) -> None:
        if name in self.form:
            self.read.append(name)

    def get(self, name: str, default=None):
        self._note(name)
        return self.form.get(name, default)

    def __getitem__(self, name: str):
        self._note(name)
        return self.form[name]

    def getlist(self, name: str) -> list:
        self._note(name)
        return _values(self.form, name)

    def __contains__(self, name: object) -> bool:
        return name in self.form

    def __iter__(self):
        return iter(self.form)

    def __len__(self) -> int:
        return len(self.form)

    def keys(self):
        return self.form.keys()

    def items(self):
        return self.form.items()

    @contextmanager
    def section(self, section: str | None, field: str | None = None, loc: Callable[[tuple], str] | None = None):
        """Errors inside become `Rejected` in `section`: about `field`, the field the error names (`FieldError`, or
        through `loc` a Pydantic error's location), or the field read here whose value the message quotes."""
        self.read = []
        try:
            yield
        except Rejected:
            raise
        except (ValueError, ValidationError, KeyError, GeocodingError) as e:
            raise Rejected(error_message(e), section, field or self._field_of(e, loc)) from e

    def _field_of(self, e: Exception, loc: Callable[[tuple], str] | None) -> str | None:
        if isinstance(e, FieldError):
            return e.field
        if isinstance(e, ValidationError) and loc and e.errors() and e.errors()[0]["loc"]:
            return loc(e.errors()[0]["loc"])
        if isinstance(e, KeyError) and e.args:
            return str(e.args[0])
        return form_refill.quoted_field(error_message(e), _Values(self.form), list(reversed(self.read)))


class _Values:
    """A form, plain or posted, as `form_refill` reads it."""

    def __init__(self, form) -> None:
        self.form = form

    def __contains__(self, name: object) -> bool:
        return name in self.form

    def getlist(self, name: str) -> list:
        return _values(self.form, name)


def _values(form, name: str) -> list:
    if hasattr(form, "getlist"):
        return form.getlist(name)
    value = form.get(name, [])
    return [value] if isinstance(value, str) else list(value)


def read_clock(form, name: str) -> time:
    """An activity's usual start time; empty is 18:00."""
    try:
        return parse_clock(str(form.get(name) or "18:00"))
    except ValueError as e:
        raise FieldError(str(e), name) from e
