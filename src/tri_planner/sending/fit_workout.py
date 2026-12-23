"""Watch workouts as FIT workout files, to copy to a Garmin watch over USB (into ``/GARMIN/NewFiles``).

A FIT workout file holds a ``file_id`` message (type: workout), one ``workout`` message (name, sport, number of
steps) and a ``workout_step`` message per step, as the FIT SDK's profile defines them. A repeat is a step of its own
after the steps it repeats ("repeat until steps complete", back to the first of them). Targets are custom ranges: power
in watts + 1000, heart rate in bpm + 100, speed in mm/s. Swim steps keep their pace in the step's notes, since watches
don't hold swimmers to a pace; they are in metres when there is a CSS. A swim carries the pool's length and the unit
the watch shows it in (``pool_length``, ``pool_length_unit``).

Pure: the same workout and time give the same bytes.
"""

from __future__ import annotations

import struct
from datetime import UTC, datetime

from ..core.settings import Settings
from ..planning.sessions import Sport
from .watch_workouts import Goal, Kind, Repeat, StepKind, WatchStep, WatchWorkout, target_words

FIT_EPOCH = datetime(1989, 12, 31, tzinfo=UTC)
PROTOCOL_VERSION = 0x20  # 2.0
PROFILE_VERSION = 2132  # 21.32

# Global message numbers and enum values, from the FIT SDK's profile.
FILE_ID, WORKOUT, WORKOUT_STEP = 0, 26, 27
FILE_TYPE_WORKOUT = 5
MANUFACTURER_DEVELOPMENT = 255
SPORTS = {Sport.RUN: 1, Sport.BIKE: 2, Sport.SWIM: 5}
DISPLAY_METRIC, DISPLAY_STATUTE = 0, 1  # display_measure
SUB_SPORT_GENERIC, SUB_SPORT_LAP_SWIMMING = 0, 17
DURATION_TIME, DURATION_DISTANCE, DURATION_REPEAT = 0, 1, 6
TARGET_SPEED, TARGET_HEART_RATE, TARGET_OPEN, TARGET_POWER = 0, 1, 2, 4
INTENSITIES = {StepKind.ACTIVE: 0, StepKind.REST: 1, StepKind.WARM_UP: 2, StepKind.COOL_DOWN: 3}

# Base types: (number, size, struct format).
ENUM = (0x00, 1, "B")
UINT16 = (0x84, 2, "H")
UINT32 = (0x86, 4, "I")
STRING = 0x07
MAX_STRING = 254

_CRC_TABLE = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
              0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]  # fmt: skip


def crc(data: bytes, value: int = 0) -> int:
    for byte in data:
        for nibble in (byte & 0xF, byte >> 4):
            tmp = _CRC_TABLE[value & 0xF]
            value = (value >> 4) & 0x0FFF
            value = value ^ tmp ^ _CRC_TABLE[nibble]
    return value


# A field: (field number, base type or STRING, value).
Field = tuple[int, tuple[int, int, str] | int, int | str]


def _string(value: str) -> bytes:
    raw = value.encode("utf-8")[:MAX_STRING]
    # Don't cut a character in half.
    while raw:
        try:
            raw.decode("utf-8")
            break
        except UnicodeDecodeError:
            raw = raw[:-1]
    return raw + b"\x00"


def _message(global_number: int, fields: list[Field]) -> bytes:
    """A definition (local message type 0, little-endian) and its data message."""
    definition = struct.pack("<BBBHB", 0x40, 0, 0, global_number, len(fields))
    data = b"\x00"
    for number, base, value in fields:
        if base == STRING:
            raw = _string(str(value))
            definition += struct.pack("<BBB", number, len(raw), STRING)
            data += raw
        else:
            assert isinstance(base, tuple)
            definition += struct.pack("<BBB", number, base[1], base[0])
            data += struct.pack("<" + base[2], value)
    return definition + data


def _target(sport: Sport, g: Goal) -> list[Field]:
    if g.kind is Kind.POWER:
        return [(3, ENUM, TARGET_POWER), (4, UINT32, 0), (5, UINT32, g.easier + 1000), (6, UINT32, g.harder + 1000)]
    if g.kind is Kind.HEART_RATE:
        return [(3, ENUM, TARGET_HEART_RATE), (4, UINT32, 0), (5, UINT32, g.easier + 100), (6, UINT32, g.harder + 100)]
    if g.kind is Kind.PACE and sport is Sport.RUN:
        # Speed in mm/s from seconds per km: the slower pace is the lower speed.
        low, high = round(1_000_000 / g.easier), round(1_000_000 / g.harder)
        return [(3, ENUM, TARGET_SPEED), (4, UINT32, 0), (5, UINT32, low), (6, UINT32, high)]
    return [(3, ENUM, TARGET_OPEN), (4, UINT32, 0)]


def _notes(sport: Sport, s: WatchStep, settings: Settings) -> str:
    parts = []
    if sport is Sport.SWIM and s.goal.kind is Kind.PACE:
        parts.append(target_words(sport, s.goal, settings).removesuffix(" Pace"))
    elif s.goal.kind is Kind.OPEN and s.goal.rpe:
        parts.append(s.goal.rpe)
    if s.note:
        parts.append(s.note)
    return ". ".join(parts)


def _step(index: int, sport: Sport, s: WatchStep, settings: Settings) -> bytes:
    if s.metres:
        duration = [(1, ENUM, DURATION_DISTANCE), (2, UINT32, round(s.metres * 100))]
    else:
        duration = [(1, ENUM, DURATION_TIME), (2, UINT32, s.seconds * 1000)]
    fields: list[Field] = [(254, UINT16, index), (0, STRING, s.label[:1].upper() + s.label[1:])]
    fields += duration + _target(sport, s.goal) + [(7, ENUM, INTENSITIES[s.kind])]
    if notes := _notes(sport, s, settings):
        fields.append((8, STRING, notes))
    return _message(WORKOUT_STEP, fields)


def _repeat(index: int, back_to: int, count: int) -> bytes:
    return _message(
        WORKOUT_STEP,
        [(254, UINT16, index), (1, ENUM, DURATION_REPEAT), (2, UINT32, back_to), (4, UINT32, count)],
    )


def fit_file(w: WatchWorkout, settings: Settings, created: datetime) -> bytes:
    """The FIT workout file for one watch workout."""
    steps: list[bytes] = []
    for s in w.steps:
        if isinstance(s, Repeat):
            first = len(steps)
            for x in s.steps:
                steps.append(_step(len(steps), w.sport, x, settings))
            steps.append(_repeat(len(steps), first, s.count))
        else:
            steps.append(_step(len(steps), w.sport, s, settings))
    swim = w.sport is Sport.SWIM
    body = _message(
        FILE_ID,
        [
            (0, ENUM, FILE_TYPE_WORKOUT),
            (1, UINT16, MANUFACTURER_DEVELOPMENT),
            (2, UINT16, 0),
            (4, UINT32, int((created - FIT_EPOCH).total_seconds())),
        ],
    )
    pool: list[Field] = []
    if swim:
        # In metres whatever the unit, to the centimetre.
        unit = DISPLAY_STATUTE if settings.pool.yards else DISPLAY_METRIC
        pool = [(14, UINT16, round(settings.pool.length_m * 100)), (15, ENUM, unit)]
    body += _message(
        WORKOUT,
        [
            (8, STRING, w.name),
            (4, ENUM, SPORTS[w.sport]),
            (11, ENUM, SUB_SPORT_LAP_SWIMMING if swim else SUB_SPORT_GENERIC),
            (6, UINT16, len(steps)),
            *pool,
        ],
    )
    body += b"".join(steps)
    header = struct.pack("<BBHI4s", 14, PROTOCOL_VERSION, PROFILE_VERSION, len(body), b".FIT")
    header += struct.pack("<H", crc(header))
    return header + body + struct.pack("<H", crc(header + body))


def file_name(w: WatchWorkout, day: str) -> str:
    """2027-02-17-sweet-spot-intervals.fit: safe on a FAT watch drive."""
    slug = "".join(c if c.isalnum() else "-" for c in w.name.lower())
    slug = "-".join(p for p in slug.split("-") if p)[:48]
    return f"{day}-{slug}.fit"
