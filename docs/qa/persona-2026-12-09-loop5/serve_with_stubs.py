"""Run Tri Planner with every outside service stubbed, for the persona QA loop run 5 (persona H). No network:

- **Garmin**: a fake Personal API client. Its activities come from ``$QA_DIR/garmin.json`` (written by ``seed.py``),
  its daily health is synthetic (poor nights on the dates in ``$QA_DIR/poor.txt``), and while ``$QA_DIR/garmin_down``
  exists every call fails with a 503 (Garmin down) or, if the file says ``401``, a rejected key. So Sync now, a key
  save and a failing sync all run the app's real sync code.
- **intervals.icu**: a local HTTP calendar on ``QA_STUB_PORT`` that records what it was sent in ``$QA_DIR/icu.jsonl``
  and keeps the events, so moved and removed workouts can be checked. While ``$QA_DIR/icu_down`` exists it answers 503.
- **The forecast**: ``$QA_DIR/forecast.json`` (written by ``seed.py heat``); without it the fetch fails.
- **The town lookup**: a town with "Halvard" in its name is an invented conference city on America/Vancouver time;
  every other town is the invented home town ("Val-Brume") on America/Toronto time.

    QA_DIR=/tmp/qaL5/h TRI_PLANNER_DB=/tmp/qaL5/h/tri.db TRI_PLANNER_PORT=8597 QA_STUB_PORT=8598 \
        uv run python docs/qa/persona-2026-12-09-loop5/serve_with_stubs.py
"""

import io
import json
import os
import threading
import zipfile
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import uvicorn
from garmin_personal_api import HttpError

from tri_planner import send_workouts
from tri_planner.app import create_app
from tri_planner.geocoding import Place

QA_DIR = os.environ.get("QA_DIR", "/tmp/qaL5/h")
LOG = os.path.join(QA_DIR, "icu.jsonl")
STUB_PORT = int(os.environ.get("QA_STUB_PORT", "8598"))
EVENTS_FILE = os.path.join(QA_DIR, "icu_events.json")
# The calendar survives restarts of the fake clock (the real intervals.icu keeps it).
EVENTS: dict[int, dict] = (
    {int(k): v for k, v in json.load(open(EVENTS_FILE)).items()} if os.path.exists(EVENTS_FILE) else {}
)


def _keep() -> None:
    json.dump(EVENTS, open(EVENTS_FILE, "w"))


def _event_id(path: str) -> int | None:
    try:
        return int(path.split("?")[0].rstrip("/").split("/")[-1])
    except ValueError:
        return None


class Calendar(BaseHTTPRequestHandler):
    next_id = max(EVENTS, default=100)

    def _answer(self, status: int, body=None) -> None:
        data = json.dumps(body if body is not None else {}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        with open(LOG, "a") as f:
            f.write(json.dumps({"verb": self.command, "path": self.path, "body": body}) + "\n")
        return body

    def _down(self) -> bool:
        if os.path.exists(os.path.join(QA_DIR, "icu_down")):
            self._record()
            self._answer(503, {"error": "down"})
            return True
        return False

    def do_GET(self):  # noqa: N802
        if self._down():
            return
        self._answer(200, list(EVENTS.values()))

    def do_POST(self):  # noqa: N802
        if self._down():
            return
        body = self._record()
        items = body if isinstance(body, list) else [body]
        out = []
        for item in items:
            Calendar.next_id += 1
            EVENTS[Calendar.next_id] = {**item, "id": Calendar.next_id}
            out.append(EVENTS[Calendar.next_id])
        _keep()
        self._answer(200, out if isinstance(body, list) else out[0])

    def do_PUT(self):  # noqa: N802
        if self._down():
            return
        body = self._record()
        n = _event_id(self.path)
        if n not in EVENTS:
            self._answer(404, {"error": "not found"})
            return
        EVENTS[n] = {**EVENTS[n], **body, "id": n}
        _keep()
        self._answer(200, EVENTS[n])

    def do_DELETE(self):  # noqa: N802
        if self._down():
            return
        self._record()
        if EVENTS.pop(_event_id(self.path), None) is None:
            self._answer(404, {"error": "not found"})
            return
        _keep()
        self._answer(200, {})

    def log_message(self, *args):
        pass


def _days(a: date, b: date):
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


def _poor() -> set[str]:
    """Poor nights (``2027-01-05``) and middling ones (``2027-01-06:meh``) the fake Garmin reports."""
    p = os.path.join(QA_DIR, "poor.txt")
    return set(open(p).read().split()) if os.path.exists(p) else set()


def _bad(d, poor) -> str:
    if d.isoformat() in poor:
        return "poor"
    if d.isoformat() + ":meh" in poor:
        return "meh"
    return ""


def _hrv(d, poor) -> int:
    return {"poor": 44, "meh": 54}.get(
        _bad(d, poor), 62 + d.day % 7 - (4 if d.month in (1, 2) else 0)
    )  # as the stored history


class FakeGarmin:
    """Answers like Garmin's Personal API from synthetic data. Nothing here is a real person's."""

    def _check(self) -> None:
        down = os.path.join(QA_DIR, "garmin_down")
        if os.path.exists(down):
            code = int(open(down).read().strip() or "503")
            raise HttpError(status_code=code, method="GET", url="https://garmin.invalid/x", response_text="")

    def _activities(self) -> list[dict]:
        p = os.path.join(QA_DIR, "garmin.json")
        return json.load(open(p)) if os.path.exists(p) else []

    def search_activities(self, *, start, limit, start_date, end_date):
        self._check()
        found = [
            a for a in self._activities() if start_date.isoformat() <= a["startTimeGMT"][:10] <= end_date.isoformat()
        ]
        found.sort(key=lambda a: a["startTimeGMT"], reverse=True)  # newest first, as Garmin answers
        with open(os.path.join(QA_DIR, "garmin_calls.log"), "a") as f:
            f.write(f"search {start_date} {end_date} start={start} -> {len(found[start : start + limit])}\n")
        return found[start : start + limit]

    def download_activity(self, activity_id):
        self._check()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr(f"{activity_id}_ACTIVITY.fit", f"FIT {activity_id}".encode())
        return out.getvalue()

    def get_daily_hrv_summaries(self, start_date, end_date):
        self._check()
        poor = _poor()
        return {
            "hrvSummaries": [
                {"calendarDate": d.isoformat(), "lastNightAvg": _hrv(d, poor)} for d in _days(start_date, end_date)
            ]
        }

    def get_daily_sleep_summaries(self, start_date, end_date):
        self._check()
        poor = _poor()
        return [
            {
                "calendarDate": d.isoformat(),
                "sleepTimeSeconds": {"poor": 15000, "meh": 21600}.get(_bad(d, poor), 26000 + (d.day % 5) * 400),
                "sleepScores": {"overall": {"value": {"poor": 35, "meh": 60}.get(_bad(d, poor), 80)}},
            }
            for d in _days(start_date, end_date)
        ]

    def get_daily_body_battery(self, start_date, end_date):
        self._check()
        poor = _poor()
        return [
            {
                "date": d.isoformat(),
                "bodyBatteryValuesArray": [[0, 10], [1, {"poor": 25, "meh": 55}.get(_bad(d, poor), 85)]],
            }
            for d in _days(start_date, end_date)
        ]

    def get_daily_summaries(self, start_date, end_date):
        self._check()
        poor = _poor()
        return {
            "data": [
                {
                    "calendarDate": d.isoformat(),
                    "restingHeartRate": {"poor": 60, "meh": 56}.get(_bad(d, poor), 50 + d.day % 3),
                }
                for d in _days(start_date, end_date)
            ]
        }

    def get_daily_stress(self, start_date, end_date):
        self._check()
        return [
            {"calendarDate": d.isoformat(), "values": {"overallStressLevel": 22}} for d in _days(start_date, end_date)
        ]

    def get_daily_steps(self, start_date, end_date):
        self._check()
        return [{"calendarDate": d.isoformat(), "totalSteps": 11000 + d.day * 10} for d in _days(start_date, end_date)]

    def get_daily_vo2_max(self, start_date, end_date, *, sport=None):
        self._check()
        return [
            {"generic": {"calendarDate": d.isoformat(), "vo2MaxPreciseValue": 52.0}}
            for d in _days(start_date, end_date)
        ]

    def get_daily_spo2(self, calendar_date):
        self._check()
        return {"calendarDate": calendar_date.isoformat(), "averageSpO2": 97.0}

    def get_heart_rate_zones(self):
        self._check()
        return [{"sport": "DEFAULT", "lactateThresholdHeartRateUsed": 165, "maxHeartRateUsed": 182}]

    def close(self):
        pass


def fake_connect(key: str) -> FakeGarmin:
    return FakeGarmin()


def fake_geocode(name: str) -> Place:
    """Two invented places: a conference city (America/Vancouver) and home (America/Toronto)."""
    if "halvard" in name.lower():
        return Place(latitude=49.5, longitude=-123.5, timezone="America/Vancouver")
    return Place(latitude=46.1, longitude=-73.9, timezone="America/Toronto")


def stub_forecast(latitude: float, longitude: float) -> dict:
    p = os.path.join(QA_DIR, "forecast.json")
    if not os.path.exists(p):
        raise RuntimeError("forecast fetch is stubbed out in the QA run")
    return json.load(open(p))


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", STUB_PORT), Calendar)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = create_app(
        garmin_connect=fake_connect,
        watch_connect=send_workouts.connector(f"http://127.0.0.1:{STUB_PORT}"),
        forecast_fetch=stub_forecast,
        geocode=fake_geocode,
    )
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("TRI_PLANNER_PORT", "8597")))
