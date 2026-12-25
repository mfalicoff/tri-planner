// Dragging a session (or an other activity) on the week by the hour, with a mouse, a finger or a pen, as in a calendar
// (docs/design/screens/week-time-grid.html, week-phone-time-grid.html). The block itself snaps to the day under the
// pointer and to the quarter hour, with its times on it and its start on the axis; the place it came from stays in
// outline. Each day says straight away whether it can take it, the hours that can are outlined, and beside the block a
// bubble says what the time costs or why it can't be: all from the server's checks (#drag-data). Letting go at a time
// that can't take it, off the grid, or Esc, puts it back. Near the top or bottom of the screen the page scrolls.
//
// A finger picks a session up by holding it still for a moment, so the page still scrolls under a swipe. On a phone's
// Calendar, which shows one day, the seven days then take the tabs' place at the bottom: held over one, it opens.
//
// The block stays where it was dropped while the week is re-planned around it, without leaving the page, which is held
// meanwhile (replan-busy.js): the server's page (the draft, in the week's place) replaces this one with the grid where
// it was on the screen.
(() => {
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const STEP = 15;
  const HOLD = 300; // ms a finger holds still on a session to pick it up
  const DWELL = 450; // ms held over a day at the bottom of a phone before it opens
  const EDGE = 72; // px from the top or bottom of the screen where the page starts to scroll
  let data = null; // the things that can be dragged, by their key
  let light = null; // each day's sunrise and sunset
  let form = null;
  let press = null; // the pointer pressed on a block: {card, key, x, y, id, touch, timer}
  let key = null; // what is being dragged
  let drag = null; // {grid, block, says, time, dy, minutes, dock}
  let aim = null; // where it is: {day, start, ok, text, window}
  let pointer = null; // where the pointer is: {x, y}
  let scrolling = 0; // the frame that scrolls the page near an edge
  let dwell = null; // the day at the bottom of a phone the finger is over: {day, timer}
  let busy = false; // a drop is being re-planned
  let swallow = false; // the click that ends a drag doesn't follow the block's link

  const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const clock = (m) => `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
  const clamp = (v, a, b) => Math.min(Math.max(v, a), b);
  // On the page, and not in hours that are folded (an engine may lay those out all the same).
  const visible = (e) => e.getClientRects().length > 0 && !e.closest("details.hfold:not([open])");
  const sentence = (text) => text && text[0].toUpperCase() + text.slice(1);

  function load() {
    const page = JSON.parse(document.getElementById("drag-data")?.textContent || "null");
    data = page?.things || null;
    light = page?.light || [];
    form = document.getElementById("drop-form");
  }
  load();

  function make(tag, cls, ...inside) {
    const e = document.createElement(tag);
    e.className = cls;
    e.append(...inside);
    return e;
  }

  function icon(name) {
    const i = make("i", `i i-${name}`);
    i.setAttribute("aria-hidden", "true");
    return i;
  }

  // ---------- What can go where ----------
  // The windows of a day: {name, from, to, ok, reason, times, open, ...} (web/week_page.py's draft_page).
  function windowsOf(day) {
    return Object.entries(data[key].targets)
      .filter(([at]) => Number(at.split("|")[0]) === day)
      .map(([at, t]) => ({ name: at.slice(at.indexOf("|") + 1), ...t }));
  }

  // Whether it can start at a minute of a day, in which window, and what that means or why not.
  function check(day, start) {
    const end = start + drag.minutes;
    const windows = windowsOf(day);
    const t = windows.find((w) => start >= w.from && end <= w.to) || windows.find((w) => start < w.to && end > w.from);
    if (!t) {
      const verdict = data[key].days[day];
      return { ok: false, text: verdict.kind === "no" ? verdict.text : "Outside your training windows" };
    }
    const run = (t.times || []).find(([a, b]) => start >= a && start <= b);
    if (t.ok && run?.[2]) {
      const costs = [run[3].replace(/ moves$/, " moves to make room"), t.swap, t.cost].filter(Boolean).map(sentence);
      return { ok: true, window: t.name, text: costs.join(". ").replace(/^Indoors:/, "Goes indoors:") };
    }
    if (!t.ok) return { ok: false, text: t.reason || "No time free" };
    return { ok: false, text: run ? sentence(run[3]) : `The window is ${clock(t.from)}–${clock(t.to)}` };
  }

  // ---------- Picking up ----------
  // Puts a block at a minute of a day into a grid's column, in the band of hours it is in.
  function columnOf(grid, day, minute) {
    const bands = [...grid.querySelectorAll(".band")].filter(visible);
    const band = bands.find((b) => minute >= Number(b.dataset.from) && minute < Number(b.dataset.to));
    return band?.querySelector(`.col[data-day="${day}"]`);
  }

  function place(grid, day, at, minutes, e) {
    // A stretch across a fold is cut at it.
    for (const band of grid.querySelectorAll(".band")) {
      const from = Math.max(at, Number(band.dataset.from));
      const to = Math.min(at + minutes, Number(band.dataset.to));
      if (from >= to) continue;
      const part = e.cloneNode(true);
      part.style.setProperty("--at", from);
      part.style.setProperty("--len", to - from);
      band.querySelector(`.col[data-day="${day}"]`)?.append(part);
    }
  }

  function under(grid, day) {
    const mine = data[key];
    const past = mine.days[day].text === "Past";
    if (mine.outdoors && light[day] && mine.days[day].kind !== "no") {
      place(grid, day, 0, light[day][0], make("div", "dark"));
      place(grid, day, light[day][1], 1440 - light[day][1], make("div", "dark"));
    }
    for (const w of windowsOf(day)) {
      let at = w.from;
      const no = (to) => {
        if (to <= at) return;
        const e = make("div", "range no");
        // A window that can't take it on a day that can says why, where nothing covers the words.
        const covered = [...grid.querySelectorAll(`.col[data-day="${day}"] > [data-at]`)].some(
          (b) => Number(b.dataset.at) >= w.from && Number(b.dataset.at) < w.to,
        );
        if (!w.open.length && mine.days[day].kind !== "no" && !covered && !past)
          e.append(make("span", "wl", icon("blocked"), w.short));
        place(grid, day, at, to - at, e);
      };
      for (const [a, b] of w.open) {
        no(a);
        const can = make("div", "range can");
        can.dataset.window = w.name;
        place(grid, day, a, b - a, can);
        at = b;
      }
      no(w.to);
    }
  }

  function verdict(v) {
    const e = make("span", `wx verdict ${v.kind === "no" ? "no" : "ok"}`, icon({ ok: "check", swap: "swap", no: "blocked" }[v.kind]), make("span", "", v.text));
    e.title = v.text;
    return e;
  }

  function begin() {
    key = press.key;
    swallow = true;
    note("");
    const card = press.card;
    const grid = card.closest(".hg");
    const days = card.closest(".hour-days"); // a phone's Calendar: one grid a day
    const box = card.getBoundingClientRect();
    const mine = data[key];
    const block = card.cloneNode(true);
    block.removeAttribute("data-move");
    block.classList.remove("is-asked", "is-placed", "is-moved", "is-not-kept");
    block.classList.add("is-lifted");
    block.setAttribute("aria-hidden", "true");
    block.style.removeProperty("--lanes");
    block.querySelectorAll(".card-more, .status-next, .ask, .badge-warn, .mark").forEach((e) => e.remove());
    for (const a of block.querySelectorAll("a")) a.removeAttribute("href");
    const says = make("span", "says");
    block.append(says);
    drag = {
      grid,
      days,
      block,
      says,
      time: block.querySelector(".time"),
      minutes: mine.minutes,
      dy: clamp(press.y - box.top, 0, box.height),
      from: { day: Number(card.closest(".col").dataset.day), start: Number(card.dataset.at) },
      day: Number(card.closest(".col").dataset.day),
      moved: false,
    };
    document.body.classList.add("dragging");
    card.classList.add("is-source");
    for (const g of days ? days.querySelectorAll(".hg") : [grid]) {
      g.classList.add("is-dragging");
      const shown = days ? [Number(g.closest(".hour-day").dataset.day)] : [0, 1, 2, 3, 4, 5, 6];
      for (const d of shown) under(g, d);
    }
    for (const dh of days ? [] : grid.querySelectorAll(".dh")) {
      const v = verdict(mine.days[Number(dh.dataset.day)]);
      const third = dh.querySelector(".wx");
      if (third) third.before(v);
      else dh.append(v);
    }
    if (days) dock(mine);
  }

  // On a phone the days are where the tabs are.
  function dock(mine) {
    const row = make("div", "dock");
    const dates = [...document.querySelectorAll("nav.strip .dd")].map((e) => e.textContent);
    mine.days.forEach((v, d) => {
      const e = make("span", `dk ${v.kind === "no" ? "no" : "ok"}`, make("span", "dn", DAYS[d]), make("span", "dd", dates[d] || ""), icon({ ok: "check", swap: "swap", no: "blocked" }[v.kind]));
      e.dataset.day = d;
      row.append(e);
    });
    drag.msg = make("p", "dockmsg");
    drag.dock = make("div", "dockwrap", drag.msg, row);
    drag.dock.setAttribute("aria-hidden", "true");
    document.body.append(drag.dock);
    mark();
  }

  const mark = () => drag.dock?.querySelectorAll(".dk").forEach((e) => e.classList.toggle("on", Number(e.dataset.day) === drag.day));

  // Another day of the phone's Calendar, in the same place on the screen.
  function openDay(day) {
    drag.day = day;
    drag.grid = drag.days.querySelector(`.hour-day[data-day="${day}"] .hg`);
    document.dispatchEvent(new CustomEvent("week:day", { detail: { day } }));
    mark();
  }

  // ---------- Following the pointer ----------
  function minuteAt(grid, y) {
    let nearest = null;
    for (const band of [...grid.querySelectorAll(".band")].filter(visible)) {
      const r = band.getBoundingClientRect();
      const [from, to] = [Number(band.dataset.from), Number(band.dataset.to)];
      const m = clamp(from + ((y - r.top) / r.height) * (to - from), from, to - STEP);
      const far = Math.max(r.top - y, y - r.bottom, 0);
      if (!nearest || far < nearest.far) nearest = { far, m };
    }
    return Math.round(nearest.m / STEP) * STEP;
  }

  function dayAt(grid, x) {
    if (drag.days) return drag.day;
    for (const c of grid.querySelector(".band").querySelectorAll(".col")) {
      const r = c.getBoundingClientRect();
      if (x >= r.left - 2 && x < r.right + 2) return Number(c.dataset.day);
    }
    return null;
  }

  function overDock(x, y) {
    if (!drag.dock) return false;
    const r = drag.dock.getBoundingClientRect();
    if (y < r.top) {
      clearTimeout(dwell?.timer);
      dwell = null;
      return false;
    }
    const e = [...drag.dock.querySelectorAll(".dk")].find((k) => {
      const b = k.getBoundingClientRect();
      return x >= b.left - 2 && x < b.right + 2;
    });
    const day = e ? Number(e.dataset.day) : null;
    if (dwell?.day !== day) {
      clearTimeout(dwell?.timer);
      dwell = day === null || day === drag.day ? { day } : { day, timer: setTimeout(() => (openDay(day), aim && put(day, aim.start)), DWELL) };
    }
    return true;
  }

  function guide(x, y) {
    pointer = { x, y };
    if (overDock(x, y)) return;
    const { grid } = drag;
    const r = grid.getBoundingClientRect();
    const day = dayAt(grid, x);
    if (day === null || y < r.top - 40 || y > r.bottom + 60) return off();
    put(day, minuteAt(grid, y - drag.dy));
  }

  // Off the grid: the block waits at the place it came from.
  function off() {
    if (aim?.off) return;
    put(drag.from.day, drag.from.start);
    aim.off = true;
  }

  function put(day, start) {
    if (aim && !aim.off && aim.day === day && aim.start === start) return;
    const { grid, block, says, minutes, from } = drag;
    const col = columnOf(grid, day, start);
    if (!col) return;
    const home = day === from.day && start === from.start;
    const can = home ? { ok: true, text: "", window: check(day, start).window } : check(day, start);
    aim = { day, start, home, ...can };
    drag.moved ||= !home;
    col.append(block);
    block.style.setProperty("--at", start);
    block.style.setProperty("--len", Math.max(minutes, STEP));
    drag.time.textContent = `${clock(start)}–${clock(start + minutes)}`;
    block.classList.toggle("is-refused", !can.ok);
    grid.classList.toggle("is-refusing", !can.ok);
    // A session that goes indoors at that time shows so.
    const outside = block.querySelector(".i-outdoor, .i-was-outdoor");
    if (outside) {
      const inside = can.ok && /^Goes indoors/.test(can.text);
      outside.className = inside ? "i i-indoor i-was-outdoor" : "i i-outdoor";
      if (outside.nextElementSibling) outside.nextElementSibling.textContent = inside ? "Indoors" : "Outdoors";
    }
    // Its start on the axis, in place of the hour there.
    for (const f of grid.querySelectorAll(".flag")) f.remove();
    if (drag.hour) drag.hour.style.visibility = "";
    const axis = col.closest(".band").querySelector(".axis");
    const flag = make("span", "flag", clock(start));
    flag.style.setProperty("--at", start);
    axis.append(flag);
    drag.hour = [...axis.querySelectorAll(".h")].find((h) => h.textContent === clock(start));
    if (drag.hour) drag.hour.style.visibility = "hidden";
    for (const c of grid.querySelectorAll(".range.can")) {
      c.classList.toggle("on", can.ok && c.dataset.window === can.window && c.closest(".col").dataset.day === String(day));
    }
    say(day, start, home, can);
  }

  function say(day, start, home, can) {
    const { says, days, minutes } = drag;
    const back = `it stays on ${data[key].from}`;
    const parts = [];
    if (days) {
      parts.push(can.ok ? make("b", "", `${DAYS[day]} ${clock(start)}–${clock(start + minutes)}`) : make("b", "", icon("blocked"), `Not at ${clock(start)}`));
      if (can.text) parts.push(can.text);
      drag.msg.textContent = !can.ok ? `Let go here and ${back}` : home ? (drag.moved ? `Let go here and ${back}` : "Move up or down for the time, or onto a day") : "Let go to put it here in a draft";
    } else if (!can.ok) parts.push(make("b", "", icon("blocked"), `Not at ${clock(start)}`), `${can.text}. Let go here and ${back}`);
    else if (can.text) parts.push(can.text);
    says.replaceChildren(...parts);
    says.hidden = !parts.length;
    says.classList.toggle("no", !can.ok);
    // On a phone over the block, where the finger doesn't cover it; on a desktop under it. The other side where it would
    // run past the grid or under the days' heads.
    says.classList.toggle("below", !days);
    if (!says.hidden) {
      const heads = [...document.querySelectorAll(".topbar, .is-dragging .tg-head")].filter(visible);
      const top = Math.max(0, ...heads.map((e) => e.getBoundingClientRect().bottom));
      const r = says.getBoundingClientRect();
      if (days) says.classList.toggle("below", r.top < top + 4);
      else says.classList.toggle("below", r.bottom < Math.min(drag.grid.getBoundingClientRect().bottom, innerHeight));
    }
    status(can.ok ? [`${DAYS[day]} ${clock(start)}–${clock(start + minutes)}`, can.text].filter(Boolean).join(". ") : `Not at ${clock(start)}: ${can.text}`);
  }

  // The same for a screen reader.
  let saying = 0;
  function status(text) {
    clearTimeout(saying);
    saying = setTimeout(() => {
      let s = document.getElementById("drag-says");
      if (!s) {
        s = make("div", "sr-only");
        s.id = "drag-says";
        s.setAttribute("role", "status");
        document.body.append(s);
      }
      s.textContent = text;
    }, 250);
  }

  // Near the top or bottom of the screen the page scrolls under the block, faster the nearer the edge.
  function edge() {
    scrolling = 0;
    if (!key || !pointer) return;
    const heads = [".topbar", ".is-dragging .tg-head", "nav.strip"].map((s) => [...document.querySelectorAll(s)].find(visible));
    const top = Math.max(0, ...heads.filter(Boolean).map((e) => e.getBoundingClientRect().bottom).filter((b) => b < innerHeight / 2));
    const bottom = drag.dock ? drag.dock.getBoundingClientRect().top : window.innerHeight;
    if (drag.dock && pointer.y > bottom) return;
    const up = clamp((top + EDGE - pointer.y) / EDGE, 0, 1);
    const down = clamp((pointer.y - (bottom - EDGE)) / EDGE, 0, 1);
    if (!up && !down) return;
    const before = window.scrollY;
    window.scrollBy({ top: Math.round((down - up) * 16), behavior: "instant" });
    if (window.scrollY !== before) guide(pointer.x, pointer.y);
    scrolling = requestAnimationFrame(edge);
  }

  // ---------- Letting go ----------
  // The grid as it was; the block is left to whoever ends the drag.
  function clear() {
    if (press?.timer) clearTimeout(press.timer);
    clearTimeout(dwell?.timer);
    clearTimeout(saying);
    cancelAnimationFrame(scrolling);
    scrolling = 0;
    document.querySelectorAll(".hg .range, .hg .dark, .hg .flag, .dh .verdict").forEach((e) => e.remove());
    document.querySelectorAll(".hg.is-dragging").forEach((g) => g.classList.remove("is-dragging", "is-refusing"));
    if (drag?.hour) drag.hour.style.visibility = "";
    drag?.dock?.remove();
    document.body.classList.remove("dragging");
    press = key = pointer = drag = aim = dwell = null;
  }

  // Nothing changes: the block goes back to where it was picked up.
  function cancel() {
    const [d, card] = [drag, press?.card];
    clear();
    if (!d) return;
    d.says.remove();
    const back = () => {
      d.block.remove();
      card.classList.remove("is-source");
    };
    if (d.days && d.day !== d.from.day) document.dispatchEvent(new CustomEvent("week:day", { detail: { day: d.from.day } }));
    const [a, b] = [d.block.getBoundingClientRect(), card.getBoundingClientRect()];
    if (still() || !a.width || !b.width) return back();
    const glide = d.block.animate([{ transform: "none" }, { transform: `translate(${b.left - a.left}px, ${b.top - a.top}px)` }], { duration: 160, easing: "ease-out" });
    glide.finished.catch(() => {}).then(back);
  }

  let fade = 0;
  function note(text, link) {
    clearTimeout(fade);
    if (link) fade = setTimeout(() => note(""), 12000); // the draft itself says the same
    let n = document.querySelector(".drag-note");
    if (!n) {
      n = make("div", "drag-note");
      n.setAttribute("role", "status");
      document.body.append(n);
    }
    n.replaceChildren(...(text ? [document.createTextNode(text)] : []), ...(link ? [link] : []));
  }

  function drop() {
    if (!aim || aim.off || aim.home || !aim.ok) return cancel();
    const { day, start, window: name } = aim;
    const { block, says, grid } = drag;
    const card = press.card;
    const moved = { key, name: data[key].name, day, at: start, range: `${DAYS[day]} ${clock(start)}` };
    form.key.value = key;
    form.day.value = day;
    form.window.value = name;
    form.position.value = 0;
    form.start.value = clock(start);
    const body = new URLSearchParams(new FormData(form));
    clear();
    // The block waits where it was put; the place it came from stays in outline until the week is there.
    says.remove();
    block.classList.remove("is-lifted");
    block.classList.add("is-pending");
    replan(form.action, body, moved, grid, () => {
      block.remove();
      card.classList.remove("is-source");
    });
  }

  async function replan(action, body, moved, grid, back) {
    busy = true;
    // The page is held as for every form that re-plans (replan-busy.js): veiled after a moment, with a note.
    const done = window.replanBusy?.hold("Re-planning the rest of the week around it…") || (() => {});
    const undo = (text) => {
      back();
      note(text);
    };
    try {
      const response = await fetch(action, { method: "POST", body, credentials: "same-origin" });
      const at = new URL(response.url);
      if (response.redirected && !at.pathname.startsWith("/week/")) {
        location.href = response.url; // signed out meanwhile, or the week is no longer in the plan
        return;
      }
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (!response.ok) {
        undo(page.querySelector(".notice.bad")?.textContent.trim() || "Not saved: the app couldn't re-plan the week.");
        return;
      }
      history.replaceState(null, "", at.pathname + at.search);
      show(page, grid, moved);
      told(moved);
    } catch {
      undo("Not saved: the app didn't answer. The week is as it was.");
    } finally {
      done();
      busy = false;
    }
  }

  // The server's page in this one's place, its grid where the old one was on the screen; blocks glide to where they
  // went.
  function show(page, grid, moved) {
    const rect = (e) => e.getBoundingClientRect();
    const top = rect(grid).top;
    const open = [...grid.querySelectorAll("details.hfold")].map((f) => f.open);
    const were = new Map([...grid.querySelectorAll("[data-move]")].map((c) => [c.dataset.move, rect(c)]));
    const pending = grid.querySelector(".is-pending");
    if (pending) were.set(moved.key, rect(pending));
    const main = document.getElementById("main");
    main.replaceChildren(...page.getElementById("main").childNodes);
    load();
    document.dispatchEvent(new Event("week:shown")); // menus.js and week-phone.js set up the new page
    if (document.querySelector(".hour-days")) document.dispatchEvent(new CustomEvent("week:day", { detail: { day: moved.day } }));
    const now = [...document.querySelectorAll(".hg")].find(visible);
    if (!now) return;
    now.querySelectorAll("details.hfold").forEach((f, i) => (f.open = open[i] ?? false));
    window.scrollBy({ top: rect(now).top - top, behavior: "instant" });
    if (still()) return;
    for (const card of now.querySelectorAll("[data-move]")) {
      const [a, b] = [were.get(card.dataset.move), rect(card)];
      if (!a || !a.width || Math.hypot(a.left - b.left, a.top - b.top) < 24) continue;
      card.animate([{ transform: `translate(${a.left - b.left}px, ${a.top - b.top}px)` }, { transform: "none" }], {
        duration: 260,
        easing: "ease-out",
      });
    }
  }

  // How it went, with the way to the draft's Apply (it may be above the screen).
  function told(moved) {
    const draft = document.getElementById("draft");
    if (!draft) return note(document.querySelector(".notice-line")?.textContent.trim() || "");
    const card = [...draft.querySelectorAll(".hg [data-move]")].find((c) => c.dataset.move === moved.key);
    const day = card && Number(card.closest(".col").dataset.day);
    const there = card && day === moved.day && Number(card.dataset.at) === moved.at;
    const link = make("a", "btn btn-sm", there ? "Review and apply" : "See why");
    link.href = "#draft";
    link.addEventListener("click", () => note(""));
    if (there) note(`Draft: ${moved.name} is on ${moved.range}.`, link);
    else if (card) note(`Draft: ${moved.name} went to ${DAYS[day]} ${clock(Number(card.dataset.at))}, not ${moved.range}.`, link);
    else note(`Draft: ${moved.name} couldn't stay on ${moved.range}.`, link);
  }

  // ---------- The pointer ----------
  document.addEventListener("dragstart", (e) => {
    // The blocks' own links and text never start the browser's drag: the pointer drag below does it.
    if (e.target.closest?.("[data-move]")) e.preventDefault();
  });

  document.addEventListener("pointerdown", (e) => {
    const card = e.target.closest?.("[data-move]");
    swallow = false;
    if (!card || !data?.[card.dataset.move] || !form || e.button > 0 || key || busy) return;
    if (e.target.closest(".more, .menu, summary, button")) return;
    press = { card, key: card.dataset.move, x: e.clientX, y: e.clientY, id: e.pointerId, touch: e.pointerType === "touch" };
    if (press.touch) press.timer = setTimeout(() => press && (begin(), guide(press.x, press.y)), HOLD);
  });

  document.addEventListener("pointermove", (e) => {
    if (!press || e.pointerId !== press.id) return;
    if (!key) {
      const far = Math.hypot(e.clientX - press.x, e.clientY - press.y) > (press.touch ? 8 : 4);
      if (!far) return;
      if (press.touch) return clear(); // a swipe before the hold: the page scrolls
      begin();
    }
    e.preventDefault();
    guide(e.clientX, e.clientY);
    if (!scrolling) scrolling = requestAnimationFrame(edge);
  });

  // The wheel scrolls the page under a block held still.
  window.addEventListener("scroll", () => key && pointer && guide(pointer.x, pointer.y), { passive: true });

  // A finger that picked a session up moves it instead of scrolling the page.
  document.addEventListener("touchmove", (e) => key && e.preventDefault(), { passive: false });

  document.addEventListener("pointerup", (e) => {
    if (!press || e.pointerId !== press.id) return;
    if (key) {
      guide(e.clientX, e.clientY);
      drop();
    } else clear();
  });

  document.addEventListener("pointercancel", () => (key ? cancel() : press && clear()));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && key) {
      e.preventDefault();
      cancel();
    }
  });
  document.addEventListener(
    "click",
    (e) => {
      if (swallow) {
        e.preventDefault();
        e.stopPropagation();
        swallow = false;
      }
    },
    true,
  );
  // A session a finger holds still on opens no menu: the hold picks it up.
  document.addEventListener("contextmenu", (e) => press?.touch && e.target.closest?.("[data-move]") && e.preventDefault());
})();
