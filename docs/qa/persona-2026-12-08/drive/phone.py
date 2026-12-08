"""Open the Week page on a 390 px phone as persona A and run a snippet on it (``p`` and the helpers in ``pw.py``)."""

import sys

import pw

p = pw.open_page("a", w=390, h=844, phone=True)
p.goto("/week")
p.wait_for_load_state("networkidle")
exec(sys.argv[1], {**vars(pw), "p": p})  # noqa: S102 (QA snippets typed by the tester)
