"""What the browser tests measure on a page: whether it is wider than its screen, and whether an element can be
pressed where it shows."""

PAGE_WIDTH = "Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0)"


def too_wide(page, width: int) -> str | None:
    """None when the page fits the screen, else its width and the elements that stick out."""
    wide = page.evaluate(PAGE_WIDTH)
    if wide <= width:
        return None
    out = page.evaluate(
        f"""[...document.querySelectorAll("body *")].filter(e => {{
              const r = e.getBoundingClientRect();
              return r.right > {width} + 1 && r.width > 0
                && ![...e.children].some(c => c.getBoundingClientRect().right > {width} + 1);
            }}).slice(0, 5).map(e => e.tagName.toLowerCase() + (e.className ? "." + e.className : ""))"""
    )
    return f"{wide} px wide ({', '.join(out)})"


def pressable(page, locator) -> str | None:
    """None when the element is on screen and a tap at its middle lands on it (nothing fixed or sticky covers it),
    else what's wrong."""
    box = locator.bounding_box()
    if box is None:
        return "not shown"
    size = page.viewport_size
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    if not (0 <= x <= size["width"] and 0 <= y <= size["height"]):
        return f"off screen at ({x:.0f}, {y:.0f})"
    hit = locator.evaluate(
        "(e, [x, y]) => { const h = document.elementFromPoint(x, y); return e === h || e.contains(h) ? null :"
        " (h ? h.tagName.toLowerCase() + '.' + h.className : 'nothing'); }",
        [x, y],
    )
    return f"covered by {hit}" if hit else None
