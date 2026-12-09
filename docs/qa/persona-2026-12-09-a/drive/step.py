"""Open one page as the persona, run a snippet of Playwright on it, then print the page and its form fields.

    QA_NOW=2026-11-16T06:10 python step.py a /week 'print(p.url)' shot-name

The snippet sees ``p`` (the page) and every helper in ``pw.py``. Used for the third persona QA pass (persona A).
"""

import sys

import pw

DUMP = """() => [...document.querySelectorAll('form input, form select, form textarea, form button')]
  .filter(e => e.type !== 'hidden')
  .map(e => [e.tagName, e.type || '', e.name || '', (e.value || '').slice(0, 30),
             (e.innerText || e.labels?.[0]?.innerText || '').trim().replace(/\\n/g, ' ').slice(0, 60),
             e.checked ? 'X' : '', e.offsetParent === null ? '(hidden)' : ''].join(' | '))
  .join('\\n')"""

who, path, code = sys.argv[1], sys.argv[2], sys.argv[3]
shot_name = sys.argv[4] if len(sys.argv) > 4 else None
p = pw.open_page(who)
p.goto(path)
p.wait_for_load_state("networkidle")
exec(code, {**vars(pw), "p": p, "DUMP": DUMP})  # noqa: S102 (QA snippets typed by the tester)
p.wait_for_load_state("networkidle")
print("URL", p.url)
print(pw.text(p, "main" if p.locator("main").count() else "body")[:3000])
print("----")
print(p.evaluate(DUMP))
if shot_name:
    pw.shot(p, shot_name)
