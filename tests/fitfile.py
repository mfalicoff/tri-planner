"""Writes small synthetic FIT files for tests: one record message per sample, and a session summary."""

from __future__ import annotations

import struct
from datetime import UTC, datetime

FIT_EPOCH = datetime(1989, 12, 31, tzinfo=UTC)
_CRC_TABLE = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
              0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]  # fmt: skip

# (field number, size, base type, struct format, scale)
RECORD_FIELDS = {
    "timestamp": (253, 4, 0x86, "I", 1),
    "heart_rate": (3, 1, 0x02, "B", 1),
    "distance": (5, 4, 0x86, "I", 100),
    "speed": (6, 2, 0x84, "H", 1000),
    "power": (7, 2, 0x84, "H", 1),
    "cadence": (4, 1, 0x02, "B", 1),
    "enhanced_altitude": (78, 4, 0x86, "I", 5),  # stored as (m + 500) × 5
    "position_lat": (0, 4, 0x85, "i", 2**31 / 180),  # degrees, stored as semicircles; None: no position
    "position_long": (1, 4, 0x85, "i", 2**31 / 180),
}
SESSION_FIELDS = {
    "timestamp": (253, 4, 0x86, "I", 1),
    "total_distance": (9, 4, 0x86, "I", 100),
    "normalized_power": (34, 2, 0x84, "H", 1),
    "start_time": (2, 4, 0x86, "I", 1),
    "sport": (5, 1, 0x00, "B", 1),  # 1 running, 2 cycling, 3 transition, 5 swimming, 10 training
    "workout_rpe": (193, 1, 0x02, "B", 1),  # the CR-10 rating times 10; 255 invalid
}
LAP_FIELDS = {
    "total_timer_time": (8, 4, 0x86, "I", 1000),
    "total_distance": (9, 4, 0x86, "I", 100),
    "avg_heart_rate": (15, 1, 0x02, "B", 1),
    "avg_power": (19, 2, 0x84, "H", 1),
    "intensity": (23, 1, 0x00, "B", 1),  # 0 active, 1 rest
}
EVENT_FIELDS = {
    "timestamp": (253, 4, 0x86, "I", 1),
    "event": (0, 1, 0x00, "B", 1),  # 0 timer
    "event_type": (1, 1, 0x00, "B", 1),  # 0 start, 4 stop all
}


def crc(data: bytes, value: int = 0) -> int:
    for byte in data:
        for nibble in (byte & 0xF, byte >> 4):
            tmp = _CRC_TABLE[value & 0xF]
            value = (value >> 4) & 0x0FFF
            value = value ^ tmp ^ _CRC_TABLE[nibble]
    return value


def _definition(local: int, global_number: int, fields: dict) -> bytes:
    out = struct.pack("<BBBHB", 0x40 | local, 0, 0, global_number, len(fields))
    for number, size, base, _, _ in fields.values():
        out += struct.pack("<BBB", number, size, base)
    return out


def _data(local: int, fields: dict, values: dict) -> bytes:
    out = bytes([local])
    for name, (_, _, _, fmt, scale) in fields.items():
        value = values[name]
        if name in ("timestamp", "start_time"):
            value = (value - FIT_EPOCH).total_seconds()
        if name == "enhanced_altitude":
            value += 500
        if name.startswith("position_") and value is None:
            value, scale = 0x7FFFFFFF, 1
        out += struct.pack("<" + fmt, round(value * scale))
    return out


def fit_file(
    samples: list[dict],
    session: dict | list[dict] | None = None,
    laps: list[dict] | None = None,
    timer: list[tuple[datetime, bool]] | None = None,
) -> bytes:
    """``samples``: dicts with timestamp (aware datetime), heart_rate, distance (m), speed (m/s), power (W), cadence,
    enhanced_altitude (m), and position_lat and position_long (degrees). ``laps``: dicts with total_timer_time (s) and
    total_distance (m), and optionally avg_heart_rate, avg_power (W) and intensity (1: rest). ``timer``: when the timer
    stopped (True) or started again (False). ``session``: the summary, or a multisport file's, one per leg."""
    body = b""
    names = [n for n in RECORD_FIELDS if all(n in s for s in samples)] if samples else ["timestamp"]
    record = {n: RECORD_FIELDS[n] for n in names}
    body += _definition(0, 20, record)
    for s in samples:
        body += _data(0, record, s)
    if laps:
        lap_fields = {n: LAP_FIELDS[n] for n in LAP_FIELDS if all(n in lap for lap in laps)}
        body += _definition(2, 19, lap_fields)
        for lap in laps:
            body += _data(2, lap_fields, lap)
    if timer:
        body += _definition(3, 21, EVENT_FIELDS)
        for stamp, stopped in timer:
            body += _data(3, EVENT_FIELDS, {"timestamp": stamp, "event": 0, "event_type": 4 if stopped else 0})
    for one in session if isinstance(session, list) else [session] if session else []:
        fields = {n: SESSION_FIELDS[n] for n in SESSION_FIELDS if n in one}
        body += _definition(1, 18, fields) + _data(1, fields, one)
    header = struct.pack("<BBHI4s", 14, 0x20, 2100, len(body), b".FIT")
    header += struct.pack("<H", crc(header))
    data = header + body
    return data + struct.pack("<H", crc(data))
