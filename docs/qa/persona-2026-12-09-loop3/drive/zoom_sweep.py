# ruff: noqa: E501  (the page script is JavaScript in a string)
"""Every page at 320 CSS px (a 640 px screen at 200% zoom), dark mode: page width and what sticks out past the right
edge. Rolling QA loop run 3, persona F. Writes screenshots to ../zoom/."""

import os

import pw

OUT = os.path.join(pw.SHOTS, "zoom" + os.environ.get("QA_SWEEP_W", ""))
os.makedirs(OUT, exist_ok=True)
PAGES = [
    "/today",
    "/week",
    "/week/2027-06-21?move=s%3Abike-1#move",
    "/season",
    "/nutrition",
    "/health",
    "/settings",
    "/session/2027-06-21/swim-3",
    "/setup/2",
    "/setup/4",
    "/setup/5",
    "/setup/6",
    "/setup/7",
]
WIDE = """() => { const W = document.documentElement.clientWidth; const out = [];
  for (const e of document.querySelectorAll('body *')) { const r = e.getBoundingClientRect();
    if (r.width && r.right > W + 1 && getComputedStyle(e).position !== 'fixed') {
      let inScroll = false; for (let a = e.parentElement; a; a = a.parentElement) { const o = getComputedStyle(a).overflowX; if (o === 'auto' || o === 'scroll' || o === 'hidden') { inScroll = true; break; } }
      if (!inScroll) out.push((e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + '.' + [...e.classList].join('.')).slice(0, 50) + ' right=' + Math.round(r.right) + ' "' + (e.innerText || e.value || '').trim().slice(0, 30) + '"'); } }
  return [document.documentElement.scrollWidth, out.slice(0, 6)]; }"""
W = int(os.environ.get("QA_SWEEP_W", "320"))
p = pw.open_page("f", w=W, h=700, phone=W < 500, scheme="dark")
for path in PAGES:
    p.goto(path)
    p.wait_for_load_state("networkidle")
    width, wide = p.evaluate(WIDE)
    print(f"{path}: scrollWidth {width}" + ("" if width <= W else "  <-- wider than the screen"))
    for w in wide:
        print("    ", w)
    p.screenshot(path=os.path.join(OUT, path.strip("/").split("?")[0].replace("/", "-") + ".png"), full_page=False)
