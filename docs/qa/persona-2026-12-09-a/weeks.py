"""Print each stored week as a coach reads it: sessions by day with start, minutes and intensity, and the share of
hard minutes. Read-only, for the persona QA report.

    TRI_PLANNER_DB=/tmp/qa/tri.db uv run python docs/qa/persona-2026-12-09-a/weeks.py 2026-11-02 [weeks]
"""

import os
import sys
from datetime import date, timedelta

from tri_planner.store import Store

s = Store(os.environ["TRI_PLANNER_DB"])
first = date.fromisoformat(sys.argv[1])
DAYS = "Mon Tue Wed Thu Fri Sat Sun".split()
for w in range(int(sys.argv[2]) if len(sys.argv) > 2 else 1):
    monday = first + timedelta(weeks=w)
    sch = s.schedule(monday)
    if not sch:
        print(monday, "not solved")
        continue
    total = hard = 0
    rows = []
    for p in sorted(sch.placements, key=lambda p: (p.day, p.start or p.legs[0].start)):
        m = p.session.minutes
        if p.session.sport.value != "strength":
            total += m
            hard += m if p.session.hard else 0
        legs = " legs " + ",".join(f"{lg.start:%H:%M}+{lg.minutes}" for lg in p.legs) if p.legs else ""
        start = f"{p.start:%H:%M}" if p.start else "--:--"
        rows.append(
            f"  {DAYS[p.day]} {start} {p.session.name} {m}' {p.session.intensity.value}"
            f"{' KEY' if p.session.key else ''}{legs}"
        )
    for f in sch.fixed:
        name, minutes = getattr(f, "name", ""), getattr(f, "minutes", "")
        rows.append(f"  {DAYS[f.day]} {f.start:%H:%M} [{f.kind.value}] {name} {minutes}'")
    print(f"{monday} {total / 60:.1f} h endurance, hard {hard}' ({100 * hard / max(total, 1):.0f}%)")
    print("\n".join(rows))
