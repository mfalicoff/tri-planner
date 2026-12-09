"""Two tabs on the same week, persona E, loop run 2. Tab B opens its Move… panel before tab A makes a draft, then
submits it; both tabs open the Apply confirmation; A applies, then B applies and discards from its stale page.

    QA_NOW=... uv run python drive/tabs.py /week/2026-12-14 "Endurance ride>Mon" "Strength: full body>Sat"
"""

import sys
import time

import pw

week, (ta, da), (tb, db) = sys.argv[1], sys.argv[2].split(">"), sys.argv[3].split(">")
a = pw.open_page("e", w=2560, h=1440)
b = a.context.new_page()
b.set_default_timeout(15000)


def open_move(p, title, day):
    p.goto(week)
    p.wait_for_load_state("load")
    pw.tab_to(p, f"Menu for {title}")
    p.keyboard.press("Enter")
    pw.tab_to(p, "Move…")
    with p.expect_navigation():
        p.keyboard.press("Enter")
    p.wait_for_load_state("load")
    link = p.locator("#move a", has_text=day).first
    link.focus()
    with p.expect_navigation():
        p.keyboard.press("Enter")
    p.wait_for_load_state("load")
    print("panel:", p.locator("#move").inner_text()[:300].replace("\n", " / "))


def submit(p, name, tag):
    pw.tab_to(p, name)
    t = time.time()
    with p.expect_navigation():
        p.keyboard.press("Enter")
    p.wait_for_load_state("load")
    body = p.locator("main").inner_text()
    print(f"{tag} {name!r}: {round(time.time() - t, 2)} s -> {p.url}")
    i = body.find("Changes in the draft")
    print("   ", body[i : i + 300].replace("\n", " / ") if i >= 0 else body[:300].replace("\n", " / "))
    return body


open_move(b, tb, db)  # B's panel is open, waiting
open_move(a, ta, da)
submit(a, "Move into draft", "A")
submit(b, "Move into draft", "B (panel opened before A's draft)")
pw.shot(b, "20-tabs-b-draft", full=False)
for p in (a, b):
    p.goto(week + "?confirm=apply#draft")
    p.wait_for_load_state("load")
print("A confirm:", a.locator("[role=dialog]").first.inner_text()[:300].replace("\n", " / "))
print("B confirm:", b.locator("[role=dialog]").first.inner_text()[:300].replace("\n", " / "))
submit(a, "Apply draft", "A")
submit(b, "Apply draft", "B (stale confirmation, draft already applied)")
pw.shot(b, "21-tabs-b-second-apply", full=False)
b.go_back()
b.wait_for_load_state("load")
b.go_back()
b.wait_for_load_state("load")
print("B back at:", b.url)
if b.get_by_role("button", name="Discard").count():
    submit(b, "Discard", "B (Discard on a draft already applied)")
