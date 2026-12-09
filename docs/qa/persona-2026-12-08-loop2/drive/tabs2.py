"""Two tabs on a week with a draft, persona E, loop run 2: both open the Apply confirmation, A applies, then B
applies from its stale confirmation, then B goes back and presses Discard and Undo on the draft that is gone.

    QA_NOW=... uv run python drive/tabs2.py /week/2026-12-14
"""

import sys
import time

import pw

week = sys.argv[1]
a = pw.open_page("e", w=2560, h=1440)
b = a.context.new_page()
b.set_default_timeout(15000)


def press(p, name, tag):
    p.wait_for_load_state("load")
    p.evaluate("document.activeElement && document.activeElement.blur()")
    pw.tab_to(p, name)
    t = time.time()
    with p.expect_navigation():
        p.keyboard.press("Enter")
    p.wait_for_load_state("load")
    body = p.locator("main").inner_text() if p.locator("main").count() else p.content()[:500]
    print(f"{tag} {name!r}: {round(time.time() - t, 2)} s -> {p.url}")
    alerts = p.locator("[role=alert], [role=status], .flash, .notice").all_inner_texts()
    print("    alerts:", [x[:200] for x in alerts])
    print("    top:", body[:250].replace("\n", " / "))
    return body


b.goto(week + "#draft")  # B: the draft, with its Undo buttons, loaded before anything happens
b.wait_for_load_state("load")
b2 = a.context.new_page()
b2.goto(week + "?confirm=apply#draft")  # a third tab sitting on the confirmation
b2.wait_for_load_state("load")
a.goto(week + "?confirm=apply#draft")
press(a, "Apply draft", "A")
press(b2, "Apply draft", "C (stale confirmation)")
pw.shot(b2, "21-tabs-second-apply", full=False)
press(b, "Undo", "B (stale draft: Undo one move)")
pw.shot(b, "22-tabs-stale-undo", full=False)
b.goto(week + "#draft")
b.wait_for_load_state("load")
