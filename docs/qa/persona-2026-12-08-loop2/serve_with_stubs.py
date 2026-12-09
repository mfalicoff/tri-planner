"""Run Tri Planner with intervals.icu and the forecast stubbed, for the persona QA loop run 2. No network: the
intervals.icu calendar is a local HTTP server on port 8482 (8484 for F) that records what it was sent in
$QA_DIR/icu.jsonl, and the forecast fetch refuses to run (``seed.py forecast`` stores a stubbed one instead).

    TRI_PLANNER_DB=/tmp/qa/tri.db TRI_PLANNER_PORT=8481 \
        uv run python docs/qa/persona-2026-12-08-loop2/serve_with_stubs.py
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import uvicorn

from tri_planner import send_workouts
from tri_planner.app import create_app
from tri_planner.geocoding import Place

LOG = os.path.join(os.environ.get("QA_DIR", "/tmp/qaL2/e"), "icu.jsonl")
STUB_PORT = int(os.environ.get("QA_STUB_PORT", "8482"))


class Calendar(BaseHTTPRequestHandler):
    next_id = 1

    def _answer(self, status: int, body: dict | None = None) -> None:
        data = json.dumps(body or {}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _record(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        with open(LOG, "a") as f:
            f.write(json.dumps({"verb": self.command, "path": self.path, "body": body}) + "\n")
        return body

    def do_POST(self):  # noqa: N802
        self._record()
        Calendar.next_id += 1
        self._answer(200, {"id": Calendar.next_id})

    def do_PUT(self):  # noqa: N802
        self._record()
        self._answer(200, {})

    def do_DELETE(self):  # noqa: N802
        self._record()
        self._answer(200, {})

    def log_message(self, *args):
        pass


def fake_geocode(name: str) -> Place:
    """Every town is the same invented lakeside place (America/Toronto time, persona E).

    Setup's town lookup never leaves the machine."""
    return Place(latitude=44.0, longitude=-79.4, timezone="America/Toronto")


def no_forecast(latitude: float, longitude: float) -> dict:
    raise RuntimeError("forecast fetch is stubbed out in the QA run")


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", STUB_PORT), Calendar)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = create_app(
        watch_connect=send_workouts.connector(f"http://127.0.0.1:{STUB_PORT}"),
        forecast_fetch=no_forecast,
        geocode=fake_geocode,
    )
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("TRI_PLANNER_PORT", "8481")))
