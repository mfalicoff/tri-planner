"""Open one page as the persona, run a snippet of Playwright on it, then print the page and its form fields.

    QA_NOW=2026-12-21T07:00+11:00 python step.py d /week 'print(p.url)' shot-name
    QA_NOW=2026-12-21T07:00+11:00 python step.py d /week/2026-12-21 @snippets/shift.snippet shot-name  # a snippet file

The snippet sees ``p`` (the page) and every helper in ``pw.py``.
QA_PHONE=1 opens it on a 390 px phone; QA_W sets the width. QA_ZOOM=2 emulates 200% browser zoom (the CSS
viewport halves). QA_SLOW=latency,down,up (ms, kB/s) throttles the network. Rolling QA loop run 3, persona F.
QA_BROWSER_TZ sets the browser time zone and QA_NOW its clock.
"""

import os
import sys
import time

import pw

DUMP = """() => [...document.querySelectorAll('form input, form select, form textarea, form button')]
  .filter(e => e.type !== 'hidden')
  .map(e => [e.tagName, e.type || '', e.name || '', (e.value || '').slice(0, 30),
             (e.innerText || e.labels?.[0]?.innerText || '').trim().replace(/\\n/g, ' ').slice(0, 60),
             e.checked ? 'X' : '', e.offsetParent === null ? '(hidden)' : ''].join(' | '))
  .join('\\n')"""

who, path, code = sys.argv[1], sys.argv[2], sys.argv[3]
if code.startswith("@"):  # a snippet in a file
    code = open(code[1:]).read()
shot_name = sys.argv[4] if len(sys.argv) > 4 else None
phone = bool(os.environ.get("QA_PHONE"))
zoom = float(os.environ.get("QA_ZOOM", "1"))
w = int(int(os.environ.get("QA_W", "390" if phone else "1440")) / zoom)
p = pw.open_page(
    who,
    w=w,
    h=int(int(os.environ.get("QA_H", "844" if phone else "900")) / zoom),
    phone=phone,
    scheme=os.environ.get("QA_SCHEME", "light"),
    sign_in=not os.environ.get("QA_NOSIGN"),
)
t0 = time.time()
p.goto(path)
p.wait_for_load_state("networkidle")
print("LOAD", round(time.time() - t0, 2), "s")
exec(code, {**vars(pw), "p": p, "DUMP": DUMP})  # noqa: S102 (QA snippets typed by the tester)
p.wait_for_load_state("networkidle")
print("URL", p.url)
print(pw.text(p, "main" if p.locator("main").count() else "body")[:3000])
print("----")
print(p.evaluate(DUMP))
if shot_name:
    pw.shot(p, shot_name)
