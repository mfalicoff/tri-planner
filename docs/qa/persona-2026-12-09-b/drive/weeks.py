"""Print every week's sessions (day, start, title, minutes, tags) from the desktop Week page, as the athlete sees them.

QA_NOW=2026-12-14T05:45 python weeks.py 2026-12-07 10
"""

import datetime as dt
import sys

import pw

p = pw.open_page("b")
first, count = dt.date.fromisoformat(sys.argv[1]), int(sys.argv[2])
for i in range(count):
    d = first + dt.timedelta(weeks=i)
    p.goto(f"/week/{d}")
    p.wait_for_load_state("networkidle")
    print("=====", pw.text(p).split("\n")[0], "·", pw.text(p).split("\n")[2])
    rows = p.evaluate("""() => [...document.querySelectorAll('td[data-day] .card-slot')]
      .filter(s => s.offsetParent !== null)
      .map(s => { const td = s.closest('td,[data-day]'); return [td ? (td.dataset.day || td.cellIndex) : '?',
        s.innerText.replace(/\\n+/g, ' · ')]; })""")
    for day, t in rows:
        print("  ", day, t)
