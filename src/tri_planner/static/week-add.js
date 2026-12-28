// Add a session on top of the plan (docs/design/screens/week-add-session.html; the rules are planning/added.py's).
// Without this script the day's menu opens the dialog as a page, and each of its controls loads the page again.
//
// On the week by the hour, free time in a training window is a target (`data-free` on a day's column, minutes after
// midnight): under the pointer the stretch a session would take shows, from the quarter hour pointed at, and a click
// or a tap opens the dialog there. In the dialog, a control that changes what is listed draws only the dialog again.
(() => {
  const STEP = 15;
  const USUAL = 45;
  const phone = matchMedia("(max-width: 899px)");
  const clock = (m) => `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
  const layer = () => document.querySelector("#sheet.add-layer");

  function spans(col) {
    return (col.dataset.free || "")
      .split(" ")
      .filter(Boolean)
      .map((s) => s.split("-").map(Number));
  }

  // The stretch a session would take at a point of a day's column: from the quarter hour there, 45 minutes or what is
  // free. Nothing over a session or blocked time, or outside the free time.
  function stretch(col, event) {
    if (event.target.closest(".ev, .busy, .slot.on, .ghost, .dropped-here, .day-more")) return null;
    const band = col.closest(".band");
    if (!band) return null;
    const from = Number(band.dataset.from);
    const to = Number(band.dataset.to);
    const box = col.getBoundingClientRect();
    if (!box.height) return null;
    const minute = from + ((event.clientY - box.top) / box.height) * (to - from);
    const span = spans(col).find(([a, b]) => a <= minute && minute < b);
    if (!span) return null;
    let at = Math.max(Math.ceil(span[0] / STEP) * STEP, Math.floor(minute / STEP) * STEP);
    if (at + STEP > span[1]) at = span[0];
    const room = span[1] - at;
    if (room < STEP) return null;
    return { at, len: Math.min(USUAL, Math.floor(room / STEP) * STEP) };
  }

  function href(col, at) {
    const day = col.dataset.day;
    return `${location.pathname}?add=${day}@${clock(at)}&on=${day}`;
  }

  function slot(col, s, on) {
    const a = document.createElement(on ? "div" : "a");
    a.className = on ? "slot on" : "slot";
    a.style.setProperty("--at", s.at);
    a.style.setProperty("--len", s.len);
    if (!on) {
      a.href = href(col, s.at);
      a.dataset.sheet = "";
      a.dataset.key = `add:${col.dataset.day}`;
      a.setAttribute("aria-label", `Add a session at ${clock(s.at)}`);
    }
    const words = document.createElement("b");
    const plus = document.createElement("i");
    plus.className = "i i-plus";
    plus.setAttribute("aria-hidden", "true");
    words.append(plus, on ? "New session" : "Add a session");
    const times = document.createElement("span");
    times.className = "num";
    times.textContent = `${clock(s.at)}–${clock(s.at + s.len)}`;
    a.append(words, times);
    return a;
  }

  let shown = null; // the target under the pointer, with its start on the axis

  function clear() {
    if (!shown) return;
    shown.slot.remove();
    shown.flag.remove();
    shown = null;
  }

  function show(col, s) {
    if (shown && shown.col === col && shown.at === s.at) return;
    clear();
    const el = slot(col, s, false);
    col.append(el);
    const flag = document.createElement("span");
    flag.className = "flag";
    flag.style.setProperty("--at", s.at);
    flag.textContent = clock(s.at);
    const axis = col.closest(".band").querySelector(".axis");
    if (axis) axis.append(flag);
    shown = { col, at: s.at, slot: el, flag };
  }

  document.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse" || layer() || document.querySelector(".dragging")) return clear();
    const over = e.target.closest ? e.target.closest(".slot:not(.on)") : null;
    if (over) return; // on the target itself: it stays
    const col = e.target.closest ? e.target.closest(".hg .col[data-free]") : null;
    const s = col && stretch(col, e);
    if (s) show(col, s);
    else clear();
  });
  document.addEventListener("pointerleave", clear);

  // A tap, or a click that the pointer's target didn't take: the dialog at the time pointed at.
  document.addEventListener("click", (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || layer()) return;
    if (e.target.closest("a, button, summary, input, select, label")) return;
    const col = e.target.closest(".hg .col[data-free]");
    const s = col && stretch(col, e);
    if (!s) return;
    e.preventDefault();
    const link = slot(col, s, false);
    col.append(link);
    link.click(); // as a link: a phone opens it as a sheet (week-phone.js), a desktop as the page with its dialog
    link.remove();
  });

  // The stretch the open dialog is about, on the grid behind it.
  function mark() {
    document.querySelectorAll(".slot.on").forEach((el) => el.remove());
    const l = layer();
    if (!l || !l.dataset.at) return;
    const at = Number(l.dataset.at);
    const len = Number(l.dataset.len);
    for (const col of document.querySelectorAll(`.hg .col[data-day="${l.dataset.day}"]`)) {
      const band = col.closest(".band");
      if (band && Number(band.dataset.from) <= at && at < Number(band.dataset.to)) col.append(slot(col, { at, len }, true));
    }
  }

  // What a control is, to find it again in the dialog drawn anew.
  function nameOf(el) {
    if (!el || !el.name) return null;
    const same = [...el.form.elements].filter((x) => x.name === el.name && x.value === el.value && x.type === el.type);
    const byName = [...el.form.elements].filter((x) => x.name === el.name && x.type === el.type);
    return { name: el.name, value: el.value, type: el.type, n: byName.indexOf(el), exact: same.length === 1, go: el.name === "go" };
  }

  function findAgain(form, was) {
    if (!was) return null;
    const items = [...form.elements].filter((x) => x.name === was.name && x.type === was.type);
    if (was.go) return items.find((x) => x.value === was.value && !x.disabled) || null;
    return items[was.n] || null;
  }

  let drawing = 0;

  async function redraw(form, go, from) {
    const data = new FormData(form);
    data.delete("go");
    if (go) data.set("go", go);
    const url = `${form.action}?${new URLSearchParams(data)}`;
    const was = nameOf(from);
    const mine = ++drawing;
    let next;
    try {
      const response = await fetch(url, { credentials: "same-origin" });
      if (!response.ok) throw new Error(String(response.status));
      next = new DOMParser().parseFromString(await response.text(), "text/html").querySelector("#sheet.add-layer");
    } catch {
      next = null;
    }
    if (mine !== drawing) return; // a later press answered first
    const old = layer();
    if (!next || !old) {
      location.href = url; // the dialog as a page, as without this script
      return;
    }
    if (old.dataset.fetched) next.dataset.fetched = "1";
    const scroll = old.querySelector(".sh-body") ? old.querySelector(".sh-body").scrollTop : 0;
    old.replaceWith(next);
    const body = next.querySelector(".sh-body");
    if (body) body.scrollTop = scroll;
    const again = findAgain(next.querySelector("form"), was) || next.querySelector(".sheet");
    if (again) {
      if (again.classList.contains("sheet")) again.setAttribute("tabindex", "-1");
      again.focus({ preventScroll: true });
    }
    mark();
  }

  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.id !== "add-form" || !layer()) return;
    const by = e.submitter;
    if (by && by.getAttribute("formmethod") === "post") return; // Add session: the form posts
    e.preventDefault();
    redraw(form, by && by.name === "go" ? by.value : "", by || document.activeElement);
  });

  // Back to the workouts from the builder: with what was built kept, should the builder open again.
  document.addEventListener("click", (e) => {
    const back = e.target.closest ? e.target.closest("#sheet.add-layer a[data-go]") : null;
    const form = document.getElementById("add-form");
    if (!back || !form || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    redraw(form, back.dataset.go, null);
  });

  // A workout picked, a step's length or zone changed: what the dialog says follows.
  document.addEventListener("change", (e) => {
    const el = e.target;
    if (!el.matches || !el.matches("#add-form [data-redraw]")) return;
    redraw(el.form, "", el);
  });

  // On a desktop the dialog is the page's own: Escape closes it. A phone's sheet is week-phone.js's.
  document.addEventListener("keydown", (e) => {
    const l = layer();
    if (e.key !== "Escape" || !l || phone.matches) return;
    e.preventDefault();
    location.href = l.dataset.close || location.pathname;
  });

  // The free time takes taps itself, for the browsers that move a tap to the nearest thing that does (see week.css).
  for (const col of document.querySelectorAll(".hg .col[data-free]")) col.addEventListener("click", () => {});

  mark();
  // A phone's sheet is put on the page by week-phone.js: the stretch behind it follows.
  new MutationObserver(() => {
    const l = layer();
    const marked = document.querySelector(".slot.on");
    if (!!l !== !!marked) mark();
  }).observe(document.body, { childList: true, subtree: true });
})();
