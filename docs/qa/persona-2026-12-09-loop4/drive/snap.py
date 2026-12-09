"""Print every finished and upcoming week's Week page text (persona G), to compare before and after settings churn.
QA_NOW=... uv run python snap.py out.txt [first monday] [last monday]"""

import re
import sys
from datetime import date, timedelta

import pw

p = pw.open_page("g", w=1366, h=900)
out = open(sys.argv[1], "w")
d = date.fromisoformat(sys.argv[2] if len(sys.argv) > 2 else "2026-12-14")
last = date.fromisoformat(sys.argv[3] if len(sys.argv) > 3 else "2027-01-25")
while d <= last:
    p.goto(f"/week/{d}")
    t = p.locator("main").inner_text()
    t = t[: t.find("Other activities this week")] if "Other activities this week" in t else t
    out.write(f"===== {d}\n{re.sub(chr(10) + '+', chr(10), t)}\n")
    d += timedelta(weeks=1)
p.goto("/season")
out.write("===== season\n" + p.locator("main").inner_text()[:1500])
