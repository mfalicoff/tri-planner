"""Apple Health import through Health Auto Export: daily calories, carbohydrate, protein, fat and body weight.

Health Auto Export is an iPhone app that posts Apple Health data as JSON to a URL (its "REST API" automation).
The athlete creates a token in Settings and adds it to the automation as a header,
``Authorization: Bearer <token>``. The endpoint, ``POST /api/health``, checks that token itself instead of a
session (it is one of ``Auth.open_prefixes``). Only the token's SHA-256 hash and its last 4 characters are
stored; the token is shown for a few minutes after it is created (``TokenRequests``: a double-click or a
resubmitted form makes one token), and a new token stops the old one. Values no person can have (``LIMITS``) and
days after today are skipped, and the answer counts them.

The payload, as Health Auto Export documents it (Health Metrics, JSON, Version 1 or 2)::

    {"data": {"metrics": [{"name": "dietary_energy", "units": "kcal",
                           "data": [{"date": "2027-02-16 00:00:00 -0500", "qty": 2450, "source": "..."}]}]}}

The parser is tolerant: unknown metrics and malformed points are ignored, metric names are matched loosely
(``dietary_energy``, ``Dietary Energy``), energy may come in kJ, weight in lb or g, macros in mg, and readings
may be daily summaries or individual samples (summed per day for food, averaged for weight). The day is the
calendar date the app wrote, which is the phone's local day.

``nutrition_days`` holds every source's days (MacroFactor's export too, from ``macrofactor.py``); ``daily``
merges them into one row per day, so a day two sources sent is read once.

Each request replaces, for every day it contains, the values of the metrics it contains: posting the same day
again replaces that day's values, and a request with only weight leaves that day's food alone.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .settings import Settings
from .store import Store
from .sync_status import when

PATH = "/api/health"
SOURCE = "health-auto-export"
TOKEN_NAME = "health-auto-export"
# A day's summary from every metric is a few kB; individual samples over a long backfill can be much more.
MAX_BODY_BYTES = 20 * 1024 * 1024
# The "Receiving" badge shows while data has arrived this recently.
RECEIVING_WITHIN = timedelta(hours=48)

SCHEMA = """
create table if not exists import_tokens (
    name text primary key,
    token_hash text not null,
    last4 text not null,
    created_at text not null
);
create table if not exists nutrition_days (
    source text not null,
    day text not null,
    calories_kcal real,
    carbohydrate_g real,
    protein_g real,
    fat_g real,
    weight_kg real,
    expenditure_kcal real,
    trend_weight_kg real,
    steps real,
    updated_at text not null,
    primary key (source, day)
);
"""

FIELDS = ("calories_kcal", "carbohydrate_g", "protein_g", "fat_g", "weight_kg")
# Daily values only some sources send (MacroFactor's expenditure estimate and trend weight, and steps).
EXTRA_FIELDS = ("expenditure_kcal", "trend_weight_kg", "steps")
ALL_FIELDS = FIELDS + EXTRA_FIELDS
# Which source wins a field when several sent the same day: the first in this list that has a value.
# MacroFactor is where food is logged (it also writes it to Apple Health), so its own export comes first.
SOURCE_ORDER = ("macrofactor", SOURCE)

# Normalised metric name -> field. Names are Apple Health's display names in snake_case.
METRICS = {
    "dietary_energy": "calories_kcal",
    "dietary_energy_consumed": "calories_kcal",
    "energy_consumed": "calories_kcal",
    "carbohydrates": "carbohydrate_g",
    "carbohydrate": "carbohydrate_g",
    "dietary_carbohydrates": "carbohydrate_g",
    "protein": "protein_g",
    "dietary_protein": "protein_g",
    "total_fat": "fat_g",
    "fat_total": "fat_g",
    "dietary_fat_total": "fat_g",
    "fat": "fat_g",
    "weight_body_mass": "weight_kg",
    "body_mass": "weight_kg",
    "body_weight": "weight_kg",
    "weight": "weight_kg",
}

# Field -> unit (lower case) -> factor to the field's unit. A unit not listed for its field drops the metric,
# rather than storing a value in the wrong unit. A missing unit is taken as the field's own.
UNITS: dict[str, dict[str, float]] = {
    "calories_kcal": {"kcal": 1.0, "cal": 1.0, "calories": 1.0, "kilocalories": 1.0, "kj": 1 / 4.184},
    "carbohydrate_g": {"g": 1.0, "grams": 1.0, "mg": 0.001, "kg": 1000.0},
    "protein_g": {"g": 1.0, "grams": 1.0, "mg": 0.001, "kg": 1000.0},
    "fat_g": {"g": 1.0, "grams": 1.0, "mg": 0.001, "kg": 1000.0},
    "weight_kg": {"kg": 1.0, "kilograms": 1.0, "lb": 0.45359237, "lbs": 0.45359237, "g": 0.001, "st": 6.35029318},
}
DEFAULT_UNIT = {"calories_kcal": "kcal", "weight_kg": "kg"}  # the rest default to g

# Food is eaten through the day, so samples add up; weight readings are averaged.
SUMMED = frozenset({"calories_kcal", "carbohydrate_g", "protein_g", "fat_g"})


def _body_weight_range() -> tuple[float, float]:
    """The body weights Settings accepts (``Settings.body_weight_kg``)."""
    meta = Settings.model_fields["body_weight_kg"].metadata
    low = next(m.ge for m in meta if getattr(m, "ge", None) is not None)
    high = next(m.le for m in meta if getattr(m, "le", None) is not None)
    return float(low), float(high)


# Field -> the values a person can have in one day, inclusive. A value outside is a glitch (a scale reading 0, a unit
# mix-up, a typo): it is skipped on import, and ignored if an earlier import stored it. Body weight is the range
# Settings accepts; the others are well beyond any athlete's day (the hardest ultra-endurance days reach about
# 10,000 kcal and 1,500 g of carbohydrate).
LIMITS: dict[str, tuple[float, float]] = {
    "calories_kcal": (0.0, 20_000.0),
    "carbohydrate_g": (0.0, 3_000.0),
    "protein_g": (0.0, 1_000.0),
    "fat_g": (0.0, 1_000.0),
    "weight_kg": _body_weight_range(),
    "expenditure_kcal": (0.0, 20_000.0),
    "trend_weight_kg": _body_weight_range(),
    "steps": (0.0, 200_000.0),
}


def plausible(field: str, value: float | None) -> bool:
    """True when ``value`` is one a person can have in a day for ``field`` (``LIMITS``)."""
    if value is None or value != value:  # NaN
        return False
    low, high = LIMITS.get(field, (0.0, float("inf")))
    return low <= value <= high


_DAY = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})")


@dataclass(frozen=True)
class NutritionDay:
    """One day from one source. Fields the source didn't send are None."""

    source: str
    day: date
    calories_kcal: float | None = None
    carbohydrate_g: float | None = None
    protein_g: float | None = None
    fat_g: float | None = None
    weight_kg: float | None = None
    expenditure_kcal: float | None = None
    trend_weight_kg: float | None = None
    steps: float | None = None


@dataclass(frozen=True)
class TokenStatus:
    last4: str
    created_at: datetime


@dataclass(frozen=True)
class ImportStatus:
    """What Settings shows: the token, when data last arrived, and the newly created token (shown once)."""

    token: TokenStatus | None
    last_received: datetime | None
    receiving: bool
    new_token: str | None = None


# Storage


def ensure_tables(store: Store) -> None:
    store.db.executescript(SCHEMA)
    columns = {row[1] for row in store.db.execute("pragma table_info(nutrition_days)")}
    with store.db:
        for field in EXTRA_FIELDS:
            if field not in columns:  # a table made before these fields
                store.db.execute(f"alter table nutrition_days add column {field} real")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(store: Store, now: datetime | None = None) -> str:
    """Create a token, replacing any earlier one, and return it. Only its hash and last 4 characters are kept."""
    token = secrets.token_urlsafe(32)
    created = now or datetime.now().astimezone()
    with store.db:
        store.db.execute(
            "insert into import_tokens (name, token_hash, last4, created_at) values (?, ?, ?, ?) "
            "on conflict(name) do update set token_hash = excluded.token_hash, last4 = excluded.last4, "
            "created_at = excluded.created_at",
            (TOKEN_NAME, _hash(token), token[-4:], created.isoformat()),
        )
    return token


# How long after a token is created the page it redirects to can show it (a reload, or a double-click's second post).
SHOW_TOKEN_FOR = timedelta(minutes=5)
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")


def request_id() -> str:
    """A fresh id for one Create token form."""
    return secrets.token_urlsafe(16)


class TokenRequests:
    """One token per Create token form, however many times it is posted.

    Settings' form carries a random request id. The first post with an id creates the token; another post with the
    same id (a double-click, a resubmitted form) gets that token instead of replacing it. The token is kept in this
    process's memory only, for ``SHOW_TOKEN_FOR``, so the page the post redirects to can show it: it is never
    stored, logged or put in a URL (the URL carries the request id).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._made: dict[str, tuple[str, datetime]] = {}

    def create(self, store: Store, form_id: str, now: datetime) -> str:
        """Create the form's token unless it was already, and return the id to show it under."""
        if not _REQUEST_ID.fullmatch(form_id or ""):
            form_id = request_id()
        with self._lock:
            self._forget(now)
            if form_id not in self._made:
                self._made[form_id] = (new_token(store, now), now)
        return form_id

    def shown(self, store: Store, form_id: str | None, now: datetime) -> str | None:
        """The token created under ``form_id`` while it is recent and still the one in force, else None."""
        with self._lock:
            self._forget(now)
            made = self._made.get(form_id or "")
        if made is None or not check_token(store, made[0]):
            return None
        return made[0]

    def _forget(self, now: datetime) -> None:
        for key, (_, at) in list(self._made.items()):
            if not timedelta(0) <= now - at <= SHOW_TOKEN_FOR:
                del self._made[key]


def token_status(store: Store) -> TokenStatus | None:
    row = store.db.execute("select last4, created_at from import_tokens where name = ?", (TOKEN_NAME,)).fetchone()
    return TokenStatus(row[0], datetime.fromisoformat(row[1])) if row else None


def check_token(store: Store, presented: str | None) -> bool:
    """True when ``presented`` is the current token. Compares hashes in constant time."""
    row = store.db.execute("select token_hash from import_tokens where name = ?", (TOKEN_NAME,)).fetchone()
    if row is None or not presented:
        return False
    return hmac.compare_digest(_hash(presented), row[0])


def save_days(store: Store, days: Iterable[NutritionDay], fields_by_day: Mapping[date, set[str]]) -> None:
    """Replace, for each day, the fields the request sent; other fields of the day stay as they were."""
    now = datetime.now().astimezone().isoformat()
    with store.db:
        for d in days:
            sent = fields_by_day.get(d.day, set())
            values = [getattr(d, f) for f in FIELDS]
            updates = ", ".join(f"{f} = excluded.{f}" if f in sent else f"{f} = nutrition_days.{f}" for f in FIELDS)
            store.db.execute(
                f"insert into nutrition_days (source, day, {', '.join(FIELDS)}, updated_at) "
                f"values (?, ?, ?, ?, ?, ?, ?, ?) "
                f"on conflict(source, day) do update set {updates}, updated_at = excluded.updated_at",
                (d.source, d.day.isoformat(), *values, now),
            )
    store.set_state(_last_received_key(), now)


def nutrition_days(store: Store, source: str | None = None) -> list[NutritionDay]:
    sql = f"select source, day, {', '.join(ALL_FIELDS)} from nutrition_days"
    where, args = (" where source = ?", (source,)) if source else ("", ())
    rows = store.db.execute(sql + where + " order by day, source", args)
    return [NutritionDay(r[0], date.fromisoformat(r[1]), *r[2:]) for r in rows]


def daily(store: Store) -> list[NutritionDay]:
    """One row per day, however many sources sent it: what the nutrition features read.

    Each field comes from the first source in ``SOURCE_ORDER`` that has it, then from any other source.
    ``source`` names the sources the day's values came from, joined with "+". A value no person can have
    (``plausible``), stored before the import checked for them, is left out as if it were never sent.
    """
    rank = {name: i for i, name in enumerate(SOURCE_ORDER)}

    def order(source: str) -> tuple[int, str]:
        return rank.get(source, len(rank)), source

    by_day: dict[date, list[NutritionDay]] = defaultdict(list)
    for d in nutrition_days(store):
        by_day[d.day].append(d)
    merged = []
    for day, rows in sorted(by_day.items()):
        rows.sort(key=lambda r: order(r.source))
        values: dict[str, float] = {}
        used: set[str] = set()
        for field in ALL_FIELDS:
            row = next((r for r in rows if plausible(field, getattr(r, field))), None)
            if row is not None:
                values[field] = getattr(row, field)
                used.add(row.source)
        if values:
            merged.append(NutritionDay("+".join(sorted(used, key=order)), day, **values))
    return merged


def delete_after(store: Store, source: str, last: date) -> None:
    """Remove the days after ``last`` (today) that ``source`` stored before the import skipped future days."""
    with store.db:
        store.db.execute("delete from nutrition_days where source = ? and day > ?", (source, last.isoformat()))


def _last_received_key() -> str:
    return f"{SOURCE}.last_received"


def last_received(store: Store) -> datetime | None:
    value = store.state(_last_received_key())
    return datetime.fromisoformat(value) if value else None


def status(store: Store, now: datetime, created: str | None = None) -> ImportStatus:
    last = last_received(store)
    return ImportStatus(
        token=token_status(store),
        last_received=last,
        receiving=last is not None and now - last <= RECEIVING_WITHIN,
        new_token=created,
    )


# Parsing


def _norm_name(name: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def _day(point: Mapping) -> date | None:
    for key in ("date", "start", "startDate", "start_date"):
        value = point.get(key)
        if isinstance(value, str) and (m := _DAY.match(value)):
            try:
                return date(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                return None
    return None


def _qty(point: Mapping) -> float | None:
    for key in ("qty", "value", "quantity", "Avg", "avg"):
        value = point.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            number = float(value)
        elif isinstance(value, str):
            try:
                number = float(value)
            except ValueError:
                continue
        else:
            continue
        if number == number and abs(number) != float("inf") and number >= 0:  # not NaN, not infinite
            return number
    return None


def _metrics(payload: object) -> list:
    """The metrics list wherever it is: ``{"data": {"metrics": [...]}}``, ``{"metrics": [...]}`` or a list."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, Mapping):
        return []
    data = payload.get("data")
    if isinstance(data, Mapping) and isinstance(data.get("metrics"), list):
        return data["metrics"]
    if isinstance(payload.get("metrics"), list):
        return payload["metrics"]
    return []


@dataclass(frozen=True)
class Parsed:
    """What a payload holds: its days, the fields each day was sent with, and how many points were skipped."""

    days: list[NutritionDay]
    fields: dict[date, set[str]]
    skipped: int = 0


def parse(payload: object, today: date | None = None, source: str = SOURCE) -> Parsed:
    """Daily values from a Health Auto Export payload, and which fields each day was sent with.

    Points of the metrics read are skipped, and counted, when they can't be read (no date, no number, a unit not
    listed), fall after ``today``, or are values no person can have (``plausible``): a weight reading on its own,
    food as the day's total (a day whose total is impossible skips every point of it).
    """
    totals: dict[tuple[date, str], list[float]] = defaultdict(list)
    skipped = 0
    for metric in _metrics(payload):
        if not isinstance(metric, Mapping):
            continue
        field = METRICS.get(_norm_name(metric.get("name", "")))
        points = metric.get("data")
        if field is None or not isinstance(points, list):
            continue
        unit = str(metric.get("units") or DEFAULT_UNIT.get(field, "g")).strip().lower()
        factor = UNITS[field].get(unit)
        if factor is None:
            skipped += len(points)
            continue
        for point in points:
            day, qty = (_day(point), _qty(point)) if isinstance(point, Mapping) else (None, None)
            if day is None or qty is None or (today is not None and day > today):
                skipped += 1
            elif field not in SUMMED and not plausible(field, qty * factor):
                skipped += 1
            else:
                totals[(day, field)].append(qty * factor)

    by_day: dict[date, dict[str, float]] = defaultdict(dict)
    for (day, field), values in totals.items():
        value = round(sum(values) if field in SUMMED else sum(values) / len(values), 2)
        if plausible(field, value):
            by_day[day][field] = value
        else:
            skipped += len(values)
    days = [NutritionDay(source, day, **values) for day, values in sorted(by_day.items())]
    return Parsed(days, {day: set(values) for day, values in by_day.items()}, skipped)


# The endpoint


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "").strip()
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.headers.get("x-api-key", "").strip() or header or None


def install(app: FastAPI, store: Store, today: Callable[[], date]) -> None:
    """Create the tables, open ``/api/health`` to its own token, and add the endpoint."""
    ensure_tables(store)
    app.state.auth.open_prefixes.append(PATH)

    @app.post(PATH)
    async def receive(request: Request) -> JSONResponse:
        if not check_token(store, _bearer(request)):
            return JSONResponse(
                {"detail": "Send the token from Settings as Authorization: Bearer <token>."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
            return JSONResponse({"detail": "Too large. Send fewer days at a time."}, status_code=413)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                return JSONResponse({"detail": "Too large. Send fewer days at a time."}, status_code=413)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return JSONResponse({"detail": "Send Health Metrics as JSON."}, status_code=400)
        day = today()
        parsed = parse(payload, day)
        save_days(store, parsed.days, parsed.fields)
        delete_after(store, SOURCE, day)
        from .notifications import watching
        from .service import adapt_after_sync

        now = request.app.state.jobs.now()
        with watching(store, day, now, "sync"):
            adapt_after_sync(store, day, now)
        return JSONResponse({"days": len(parsed.days), "skipped": parsed.skipped})


def endpoint_url(request: Request) -> str:
    """The URL to paste into Health Auto Export, as this request reached the app (through a proxy too)."""
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip() or request.url.scheme
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip() or request.headers.get("host", "")
    return f"{proto}://{host}{PATH}"


def last_data_text(last: datetime | None, now: datetime, tz: tzinfo) -> str | None:
    """ "today 7:10", "yesterday 21:00", "Mon 18:00" or "Feb 3 7:10", for Settings."""
    if last is None:
        return None
    text = when(last, now, tz)
    return f"today {text}" if last.astimezone(tz).date() == now.astimezone(tz).date() else text
