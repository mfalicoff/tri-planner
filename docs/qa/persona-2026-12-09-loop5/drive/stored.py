"""Change settings that have no Settings control yet (#117: home training hours, a place open some days, running
limited), through the app's own save and re-plan (`service.save_and_replan`), as Settings' Save does. Run with the
server stopped and under the same fake clock. Persona H, rolling QA loop run 5.

    stored.py show
    stored.py set '{"home_hours": {...}, "run_limit": {...}}'   # a JSON merge into the stored settings
    stored.py facility gym "Mon, Wed, Fri 6:00–8:00, 17:00–20:00" "Closed"   # hours as `parse_hours` reads them
"""

import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from tri_planner.service import save_and_replan
from tri_planner.settings import Facility, FacilityHours, Settings
from tri_planner.store import Store

s = Store(os.environ["TRI_PLANNER_DB"])
cur = s.settings()
cmd = sys.argv[1]
if cmd == "show":
    d = cur.model_dump(mode="json")
    for k in ("facilities", "home_hours", "run_limit", "commute", "home_trainer", "home_treadmill", "timezone"):
        print(k, json.dumps(d.get(k)))
    sys.exit()
if cmd == "set":
    data = cur.model_dump(mode="json") | json.loads(sys.argv[2])
    new = Settings.model_validate(data)
elif cmd == "facility":
    fac = dict(cur.facilities)
    fac[Facility(sys.argv[2])] = FacilityHours.from_text(sys.argv[3], sys.argv[4])
    new = cur.model_copy(update={"facilities": fac})
tz = ZoneInfo(cur.timezone)
now = datetime.now(tz)
n = save_and_replan(s, cur, new, now.date(), now)
print("saved; re-planned", n, "weeks")
