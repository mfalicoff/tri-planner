"""Open a page on a 390 px phone as persona B and run a snippet (``p`` and the helpers in ``pw.py``), then print it.

QA_NOW=2026-12-06T20:05 python phone.py /setup/1 'snippet' [shot-name]
"""

import sys

import pw
from pw import DUMP

p = pw.open_page("b", w=390, h=844, phone=True)
p.goto(sys.argv[1])
p.wait_for_load_state("networkidle")
exec(sys.argv[2], {**vars(pw), "p": p, "DUMP": DUMP})  # noqa: S102 (QA snippets typed by the tester)
p.wait_for_load_state("networkidle")
print("URL", p.url)
print(pw.text(p, "main" if p.locator("main").count() else "body")[:3500])
print("----")
print(p.evaluate(DUMP))
if len(sys.argv) > 3:
    pw.shot(p, sys.argv[3])
