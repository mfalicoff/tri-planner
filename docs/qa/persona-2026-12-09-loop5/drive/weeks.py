"""Every week of the season as the Week page shows it: hours, what was dropped, and where the long sessions are.
Rolling QA loop run 5, persona H. QA_NOW sets the browser clock."""

import os
import re
from datetime import date, timedelta

import pw

p = pw.open_page("h", w=1440, h=900)
d = date.fromisoformat(os.environ.get("QA_FROM", "2026-12-14"))
while d <= date.fromisoformat(os.environ.get("QA_TO", "2027-04-26")):
    p.goto(f"/week/{d}")
    t = p.locator("main").inner_text()
    head = re.search(r"Week \d+ · \w+", t)
    hours = re.search(r"([\d.]+ h planned of [\d.]+ h)", t)
    dropped = re.findall(r"Dropped: ([^|\n]+)", t)
    longs = [m for m in re.findall(r"(Long ride|Long run|Race rehearsal brick|Brick)", t)]
    print(
        d,
        head.group(0) if head else "?",
        "|",
        hours.group(1) if hours else "",
        "|",
        "; ".join(sorted(set(dropped)))[:160],
        "|",
        ",".join(longs),
    )
    d += timedelta(weeks=1)
