"""Profile a Garmin sync and the adaptation after it on a copy of the instance database (persona H, loop run 5).

cp /tmp/qaL5/h/tri.db /tmp/qaL5/prof.db; LD_PRELOAD=$FT FAKETIME=@... uv run python prof_sync.py
"""

import cProfile
import pstats
import sys
import time

sys.path.insert(0, "docs/qa/persona-2026-12-09-loop5")
from datetime import datetime
from zoneinfo import ZoneInfo

import serve_with_stubs as st

from tri_planner import garmin, readiness
from tri_planner.secret_box import SecretBox
from tri_planner.service import adapt_after_sync
from tri_planner.store import Store

s = Store("/tmp/qaL5/prof.db")
tz = ZoneInfo("America/Toronto")
now = datetime.now(tz)
today = now.date()
box = SecretBox.from_env() if hasattr(SecretBox, "from_env") else None
pr = cProfile.Profile()
t = time.time()
pr.enable()
t0 = time.time()
garmin._sync_activities(s, st.FakeGarmin(), today.replace(day=7), today, tz)
print("activities", round(time.time() - t0, 2))
t0 = time.time()
garmin._sync_health(s, st.FakeGarmin(), today.replace(day=7), today)
print("health", round(time.time() - t0, 2))
t0 = time.time()

readiness.refresh(s, today.replace(day=7), today)
print("readiness", round(time.time() - t0, 2))
t0 = time.time()
adapt_after_sync(s, today, now)
print("adapt", round(time.time() - t0, 2))
pr.disable()
print("total", round(time.time() - t, 2))
pstats.Stats(pr).sort_stats("cumulative").print_stats(30)
