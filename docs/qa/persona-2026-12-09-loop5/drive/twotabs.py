"""Two tabs on one week (persona H, loop run 5): tab A drags and applies; tab B, opened on the draft, then presses
Apply, a move's Undo and Discard. QA_NOW sets both browsers' clocks. QA_MOVE=bike-1>4|Evening."""

import os
import re

import pw

week = os.environ.get("QA_WEEK", "2026-12-28")
a = pw.open_page("h", w=1440, h=900)
a.goto(f"/week/{week}")
a.wait_for_load_state("networkidle")
sid, dst = os.environ.get("QA_MOVE", "bike-1>4|Evening").split(">")
tip = pw.drag(a, a.locator(f'a[data-move="s:{sid}"]').first, f'td[data-drop="{dst}"]')
print("A drag tip:", tip.replace("\n", " ")[:300])
print("A draft:", re.sub(r"\n+", " | ", pw.text(a, "#draft"))[:700] if a.locator("#draft").count() else "none")
b = pw.open_page("h", w=1440, h=900)
b.goto(f"/week/{week}")
b.wait_for_load_state("networkidle")
print("B sees draft:", b.locator("#draft").count())
a.locator("a:visible", has_text="Apply draft").first.click()
a.wait_for_load_state("networkidle")
[x for x in a.get_by_role("button", name=re.compile("Apply")).all() if x.is_visible()][-1].click()
a.wait_for_load_state("networkidle")
print("A applied:", re.sub(r"\n+", " | ", pw.text(a))[:300])
# B: the stale draft's own Apply
b.locator("a:visible", has_text="Apply draft").first.click()
b.wait_for_load_state("networkidle")
btns = [x for x in b.get_by_role("button", name=re.compile("Apply")).all() if x.is_visible()]
if btns:
    btns[-1].click()
    b.wait_for_load_state("networkidle")
print(
    "B after stale Apply:",
    b.url,
    "|",
    [m.inner_text() for m in b.locator(".notice, [role=status], [role=alert]").all() if m.is_visible()][:3],
)
pw.shot(b, "21-stale-apply")
b.go_back()
b.go_back()
b.wait_for_load_state("networkidle")
und = [x for x in b.locator("#draft button, #draft a").all() if x.is_visible() and "Undo" in x.inner_text()]
print("B undo buttons on stale page:", len(und))
if und:
    und[0].click()
    b.wait_for_load_state("networkidle")
    print(
        "B after stale Undo:",
        b.url,
        "|",
        [m.inner_text() for m in b.locator(".notice, [role=status], [role=alert]").all() if m.is_visible()][:3],
    )
