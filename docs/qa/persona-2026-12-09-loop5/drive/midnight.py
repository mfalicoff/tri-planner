"""A tab left open on the week across Sunday midnight (persona H, loop run 5): Undo pressed after the week ends."""

import re
import time

import pw

p = pw.open_page("h", w=1440, h=900)
p.goto("/week/2027-01-25")
p.wait_for_load_state("networkidle")
print("before midnight, undo buttons:", len([b for b in p.get_by_role("button", name="Undo").all() if b.is_visible()]))
t0 = time.time()
while time.time() - t0 < 75:  # the server's fake clock passes 0:00 Monday
    time.sleep(5)
p.clock.fast_forward("01:20")
btn = [b for b in p.get_by_role("button", name="Undo").all() if b.is_visible()][0]
btn.click()
p.wait_for_load_state("networkidle")
print("after:", p.url)
print(
    "notices:", [m.inner_text() for m in p.locator(".notice, [role=status], [role=alert]").all() if m.is_visible()][:3]
)
print(re.sub(r"\n+", " | ", pw.text(p))[:500])
pw.shot(p, "28-finished-week-undo")
