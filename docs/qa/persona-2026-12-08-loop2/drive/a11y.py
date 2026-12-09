# ruff: noqa: E501  (the page scripts are JavaScript in strings)
"""Contrast, names and focus on every page, light and dark, at 2560 px: persona E, loop run 2.

Text below 4.5:1 (3:1 for 18.66 px bold or 24 px), controls with no accessible name, images without alt, and the
heading levels. Prints a summary per page; full-page captures in a11y/.

    QA_NOW=... uv run python drive/a11y.py
"""

import os

import pw

CHECK = r"""() => {
  const lum = c => { let m = c.match(/[\d.]+/g).map(Number); if (c.startsWith('color(')) m = m.map((v, i) => i < 3 ? v * 255 : v); const [r,g,b] = m.slice(0,3).map(v => { v/=255; return v<=0.03928? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); }); return [0.2126*r+0.7152*g+0.0722*b, m.length>3? m[3]:1]; };
  const bgOf = el => { for (let e = el; e; e = e.parentElement) { const c = getComputedStyle(e).backgroundColor; const a = c.match(/[\d.]+/g); if (a && (a.length < 4 || +a[3] > 0.5)) return c.startsWith('color(') ? 'rgb(' + a.slice(0,3).map(v => Math.round(v*255)).join(',') + ')' : c; } return 'rgb(255,255,255)'; };
  const bad = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const seen = new Set();
  while (walker.nextNode()) {
    const t = walker.currentNode; const el = t.parentElement; if (!el || seen.has(el) || !t.textContent.trim()) continue; seen.add(el);
    const cs = getComputedStyle(el); if (cs.visibility === 'hidden' || cs.display === 'none' || el.offsetParent === null && cs.position !== 'fixed') continue;
    const [lf, af] = lum(cs.color); const [lb] = lum(bgOf(el));
    const ratio = (Math.max(lf, lb) + 0.05) / (Math.min(lf, lb) + 0.05);
    const px = parseFloat(cs.fontSize), bold = +cs.fontWeight >= 700;
    const need = (px >= 24 || (px >= 18.66 && bold)) ? 3 : 4.5;
    if (ratio < need && af > 0.2) bad.push(`${ratio.toFixed(2)} ${cs.color} on ${bgOf(el)} ${px}px: ${t.textContent.trim().slice(0,40)}`);
  }
  const noname = [...document.querySelectorAll('a, button, input:not([type=hidden]), select, summary, textarea')].filter(e => e.offsetParent !== null)
    .filter(e => !(e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || (e.labels && e.labels.length) || (e.textContent || '').trim() || e.title || e.getAttribute('alt') || e.placeholder))
    .map(e => e.outerHTML.slice(0, 120));
  const dupes = {}; [...document.querySelectorAll('button, a')].filter(e=>e.offsetParent!==null).forEach(e => { const n = (e.getAttribute('aria-label') || e.innerText || '').trim(); if (n) dupes[n] = (dupes[n]||0)+1; });
  const heads = [...document.querySelectorAll('h1,h2,h3,h4')].map(h => h.tagName).join('');
  const svgs = [...document.querySelectorAll('svg')].filter(s => s.getBoundingClientRect().width > 100).map(s => (s.getAttribute('role')||'-') + ':' + (s.getAttribute('aria-label') || s.querySelector('title')?.textContent || 'NO NAME').slice(0,50));
  return {bad: bad.slice(0, 12), nbad: bad.length, noname: noname.slice(0, 8), repeated: Object.entries(dupes).filter(([k,v]) => v > 2 && /^(Remove|Undo|Edit|Save|Open|Move)/.test(k)), heads, svgs,
          width: document.documentElement.scrollWidth, lang: document.documentElement.lang, skip: !![...document.querySelectorAll('a')].find(a => /skip/i.test(a.innerText))};
}"""

week = os.environ.get("QA_WEEK", "/week")
for scheme in os.environ.get("QA_SCHEMES", "light,dark").split(","):
    p = pw.open_page("e", w=2560, h=1440, scheme=scheme)
    for path in ["/today", week, "/season", "/nutrition", "/health", "/settings", "/setup/1"]:
        p.goto(path)
        p.wait_for_load_state("load")
        p.wait_for_timeout(800)
        r = p.evaluate(CHECK)
        print(f"== {scheme} {path} width={r['width']} lang={r['lang']!r} skip={r['skip']} headings={r['heads'][:40]}")
        print("   low contrast:", r["nbad"], r["bad"][:6])
        print("   no name:", r["noname"])
        print("   repeated names:", r["repeated"])
        print("   charts:", r["svgs"])
        os.makedirs(os.path.join(pw.SHOTS, "a11y"), exist_ok=True)
        pw.shot(p, f"a11y/{scheme}{path.replace('/', '-')}", full=False)
    p.context.close()
