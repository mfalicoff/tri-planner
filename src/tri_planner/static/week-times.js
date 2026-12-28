// Edit times on the Week page (docs/design/screens/hours-drag.html): training windows, blocked time, other
// activities and opening hours set by dragging on the week by the hour. The bar above the grid is the form
// (`_times.html`, read by `web/times_form.py`): this script draws its fields on the grid and writes a drag, a key or
// a − + step back into them, so what is saved is what the fields hold, dragged or typed. Without it the page shows
// the stored week and the fields are typed.
//
// A stretch has a grip on each edge (a slider: ↑ ↓ 15 minutes, Page Up and Down an hour, Delete removes it, Escape
// puts it back), is drawn by pressing on an empty time and dragging (held for a third of a second under a finger, so
// the page still scrolls), and blocked time and activities move whole. Everything snaps to 15 minutes. Two windows,
// blocks or open stretches of a day can touch, never overlap: a dragged edge stops there and says why. Shorter than
// a stretch can be, it is dashed and nothing is kept; dragged shut, it is removed, with Restore.
(() => {
  const form = document.getElementById("times-form");
  const blob = document.getElementById("times-data");
  if (!form || !blob) return;
  const data = JSON.parse(blob.textContent);
  const STEP = data.step;
  const LAST = 24 * 60 - STEP;
  const HOLD = 300; // ms a finger rests on an empty time before it draws
  const grids = [...document.querySelectorAll(".hg.editing")];
  const live = document.getElementById("times-live");
  const narrow = matchMedia("(max-width: 899px)");
  form.classList.add("js");

  // ---------- Words ----------
  const clock = (m) => `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
  const span = (a, b) => `${clock(a)}–${clock(b)}`;
  const long = (m) => (m < 60 ? `${m} min` : m % 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}` : `${m / 60} h`);
  const snap = (m) => Math.round(m / STEP) * STEP;
  const WHAT = { windows: "window", blocked: "blocked time", activity: "activity", hours: "hours" };
  const SHORT = {
    windows: "A window is at least 30 minutes.",
    blocked: "Blocked time is at least 15 minutes.",
    activity: "An activity is at least 15 minutes.",
    hours: "Open hours are at least 30 minutes.",
  };
  // A time as the server reads it: 6, 6:30, 06:30, 6.30, 6h30.
  function minute(text) {
    const m = /^(\d{1,2})(?:[:.h](\d{0,2}))?(?::0{1,2})?$/.exec(String(text).trim().toLowerCase());
    if (!m) return null;
    const at = Number(m[1]) * 60 + Number(m[2] || 0);
    return Number(m[1]) < 24 && Number(m[2] || 0) < 60 ? at : null;
  }
  function h(tag, cls, ...kids) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    for (const k of kids) if (k !== null && k !== undefined && k !== false) n.append(k);
    return n;
  }
  const icon = (name) => Object.assign(h("i", `i i-${name}`), { ariaHidden: "true" });
  const kbd = (key) => h("kbd", "", key);
  const say = (text) => {
    if (live && live.textContent !== text) live.textContent = text;
  };

  // ---------- The fields: each stretch of each kind on each day ----------
  const groups = [...form.querySelectorAll(".tm-day")].map((el) => ({
    el,
    kind: el.dataset.kind,
    day: Number(el.dataset.day),
    place: el.dataset.place,
    prefix: el.dataset.prefix,
  }));
  const group = (kind, day, place = "") => groups.find((g) => g.kind === kind && g.day === day && g.place === (kind === "hours" ? place : ""));
  const known = new WeakMap();
  function rowOf(tm, g) {
    if (known.has(tm)) return known.get(tm);
    const was = (tm.dataset.was || "").split("-").map(Number);
    const row = {
      tm,
      g,
      start: tm.querySelector("[name$='_start']"),
      end: tm.querySelector("[name$='_end']"),
      gone: tm.querySelector(".tm-gone"),
      named: tm.querySelector("[name$='_name']"),
      was: was.length === 2 && tm.dataset.was ? was : null,
      isNew: tm.hasAttribute("data-new"),
      get from() {
        return minute(this.start.value);
      },
      get to() {
        return minute(this.end.value);
      },
      get removed() {
        return this.gone.checked;
      },
      get live() {
        return !this.removed && this.from !== null && this.to !== null && this.to > this.from;
      },
      get name() {
        if (g.kind === "activity") return data.activities.find((a) => a.id === this.named.value)?.name || "Activity";
        if (g.kind === "hours") return data.places[g.place].name;
        return g.kind === "blocked" ? "Busy" : this.named.value.trim() || "New window";
      },
      get moved() {
        return Boolean(this.was) && this.live && (this.from !== this.was[0] || this.to !== this.was[1]);
      },
      // Whether it differs from the stored week.
      get changed() {
        if (this.isNew) return this.live;
        if (!this.was) return !this.removed; // a usual window the week had removed, restored
        return this.removed || this.from !== this.was[0] || this.to !== this.was[1];
      },
      set(a, b) {
        if (this.from !== a) this.start.value = clock(a);
        if (this.to !== b) this.end.value = clock(b);
      },
    };
    known.set(tm, row);
    return row;
  }
  const rows = (g) => (g ? [...g.el.querySelectorAll(":scope > .tm:not(.closed)")].map((tm) => rowOf(tm, g)) : []);
  const liveRows = (g) => rows(g).filter((r) => r.live);

  function newRow(g, a, b, name) {
    const index = Math.max(-1, ...[...g.el.querySelectorAll("[name$='_start']")].map((f) => Number(/_(\d+)_start$/.exec(f.name)?.[1] ?? -1))) + 1;
    const blank = g.el.querySelector(":scope > template.tm-blank").innerHTML.replaceAll(`${g.prefix}_N`, `${g.prefix}_${index}`);
    const holder = document.createElement("span");
    holder.innerHTML = blank;
    const tm = holder.querySelector(".tm");
    g.el.insertBefore(tm, g.el.querySelector(":scope > .tm.closed, :scope > template"));
    const row = rowOf(tm, g);
    if (name !== undefined && row.named) row.named.value = name;
    row.start.value = clock(a);
    row.end.value = clock(b);
    return row;
  }
  function remove(row) {
    if (row.isNew) row.tm.remove();
    else row.gone.checked = true;
  }

  // ---------- What is shown: the kind, the day, the place; and what is held ----------
  const state = {
    kind: form.elements.kind.value,
    day: Number(form.elements.day.value),
    place: form.elements.place.value,
    sel: null, // the stretch drawn, dragged, stepped or just set: {row, mode, edge, ...}
    drag: null,
    pop: null, // a new activity asking which one it is
    sheet: null,
  };
  // Times the server refused that this script has no rule for stay marked until their row is typed in.
  const refused = new Map();
  for (const tm of form.querySelectorAll(".tm.bad")) {
    const bad = tm.querySelector(".invalid");
    refused.set(tm, { field: bad ? /_(\w+)$/.exec(bad.name)[1] : "start", message: tm.querySelector(".note").textContent.trim() });
  }

  const dayName = (d) => data.days[d];
  const placeOf = () => data.places[state.place];
  const windowsOf = (day) => liveRows(group("windows", day)).map((r) => ({ from: r.from, to: r.to, name: r.name, row: r }));
  // The windows of a day this form can't change (over, or away): as the page drew them.
  const drawn = new Map();
  for (const grid of grids) {
    for (const col of grid.querySelectorAll(".col[data-day]")) {
      const day = Number(col.dataset.day);
      if (group("windows", day) || drawn.has(day)) continue;
      drawn.set(
        day,
        [...col.querySelectorAll(":scope > .win")].map((w) => {
          const from = Number(w.style.getPropertyValue("--at"));
          return { from, to: from + Number(w.style.getPropertyValue("--len")), name: "" };
        }),
      );
    }
  }
  const dayWindows = (day) => (group("windows", day) ? windowsOf(day) : drawn.get(day) || []);
  // What the page drew of the days this script draws itself.
  for (const grid of grids) {
    for (const col of grid.querySelectorAll(".col[data-day]")) {
      const day = Number(col.dataset.day);
      for (const n of col.querySelectorAll(":scope > [data-own]")) {
        if (n.classList.contains("ev") ? group("activity", day) : group("windows", day)) n.remove();
      }
    }
  }

  // ---------- What can't be, as the server says it ----------
  function problems() {
    const out = new Map();
    for (const g of groups) {
      const where = g.kind === "hours" ? `${data.places[g.place].name} on ${dayName(g.day)}` : dayName(g.day);
      const ok = [];
      for (const r of rows(g)) {
        if (r.removed) continue;
        const [a, b] = [r.from, r.to];
        if (a === null || b === null) {
          const field = a === null ? "start" : "end";
          const text = (a === null ? r.start : r.end).value.trim() || "An empty time";
          out.set(r.tm, { field, message: `${where}: ${text} is not a time of day. Write it like 6:30.` });
        } else if (b <= a) {
          out.set(r.tm, { field: "end", message: `${where}: it has to end after it starts.` });
        } else if (b - a < data.shortest[g.kind]) {
          out.set(r.tm, { field: "end", message: `${where}: ${SHORT[g.kind].replace(/^./, (c) => c.toLowerCase())}` });
        } else ok.push(r);
      }
      if (g.kind === "activity") continue;
      ok.sort((x, y) => x.from - y.from || x.to - y.to);
      for (let i = 1; i < ok.length; i++) {
        const [earlier, later] = [ok[i - 1], ok[i]];
        if (later.from >= earlier.to) continue;
        const message =
          g.kind === "windows"
            ? `${where}: ${earlier.name} and ${later.name} overlap.`
            : `${where}: two ${g.kind === "blocked" ? "blocked times" : "of its open hours"} overlap.`;
        // The one the athlete changed is the one to correct.
        const at = later.changed || !earlier.changed ? later : earlier;
        out.set(at.tm, { field: "start", message, over: at === later ? earlier : later });
      }
    }
    for (const [tm, p] of refused) if (!out.has(tm) && tm.isConnected) out.set(tm, p);
    return out;
  }

  // ---------- Sessions a change leaves without a place ----------
  const inside = (s, spans) => spans.some((w) => w.from <= s.from && s.to <= w.to);
  const hoursOf = (place, day) => liveRows(group("hours", day, place)).map((r) => ({ from: r.from, to: r.to }));
  function isCut(s) {
    const wg = group("windows", s.day);
    if (wg && rows(wg).some((r) => r.changed) && !inside(s, windowsOf(s.day))) return "window";
    const bg = group("blocked", s.day);
    if (bg && liveRows(bg).some((r) => r.changed && r.from < s.to && s.from < r.to)) return "blocked";
    const hg = s.place && group("hours", s.day, s.place);
    if (hg && rows(hg).some((r) => r.changed) && !inside(s, hoursOf(s.place, s.day))) return liveRows(hg).length ? "hours" : "closed";
    return "";
  }
  const cutNow = () => data.sessions.map((s) => ({ ...s, why: isCut(s) })).filter((s) => s.why);
  const shortName = (name) => name.split(":")[0];

  // ---------- Drawing the grid from the fields ----------
  const gripRow = new WeakMap();
  let drawing = false;
  function grip(row, edge, picked) {
    const at = edge === "start" ? row.from : row.to;
    const g = h("span", "grip tz");
    g.style.setProperty("--at", at);
    g.tabIndex = picked ? 0 : -1;
    g.setAttribute("role", "slider");
    g.setAttribute("aria-orientation", "vertical");
    g.setAttribute("aria-label", `${row.name} ${edge === "start" ? "starts" : "ends"}`);
    g.setAttribute("aria-valuemin", 0);
    g.setAttribute("aria-valuemax", 24 * 60 - 1);
    g.setAttribute("aria-valuenow", at);
    g.setAttribute("aria-valuetext", clock(at));
    g.dataset.edge = edge;
    gripRow.set(g, row);
    if (state.sel && state.sel.row === row && state.sel.edge === edge && state.sel.mode === "keys") g.classList.add("focus");
    return g;
  }
  function tier(minutes) {
    for (const least of [75, 60, 45, 30]) if (minutes >= least) return `t${least}`;
    return "t15";
  }
  function activityBlock(row, phone) {
    const len = row.to - row.from;
    const t = tier(len);
    const time = h("span", "time", t === "t15" || (t === "t30" && !phone) ? clock(row.from) : span(row.from, row.to));
    const open = h("div", "open");
    if (t === "t15") open.append(h("span", "w", icon("other"), h("span", "t", row.name), time));
    else if (t === "t30") open.append(h("span", "w", h("span", "t", row.name)), h("span", "w", icon("other"), time));
    else open.append(h("span", "w", icon("other"), time), h("span", "t", row.name), h("span", "m", h("span", "", long(len))));
    const ev = h("div", `ev s-other ${t} tz`, open);
    ev.dataset.at = row.from;
    return ev;
  }
  function busyBlock(text, sub, phone) {
    const words = h("span", "", text);
    if (sub) words.append(phone ? " " : h("br"), h("span", "num", sub));
    return h("div", "busy tz", icon("blocked"), words);
  }

  function drawColumn(grid, col, cut, bad) {
    const phone = grid.classList.contains("pg");
    const day = Number(col.dataset.day);
    const band = col.closest(".band");
    const [from, to] = [Number(band.dataset.from), Number(band.dataset.to)];
    for (const n of col.querySelectorAll(":scope > .tz")) n.remove();
    const put = (node, a, b) => {
      const [top, end] = [Math.max(a, from), Math.min(b ?? a, to)];
      if (b !== undefined && end <= top) return null;
      if (b === undefined && (a < from || a > to)) return null;
      node.classList.add("tz");
      node.style.setProperty("--at", top);
      if (b !== undefined) node.style.setProperty("--len", end - top);
      col.append(node);
      return node;
    };
    const { kind, sel } = state;
    const picked = day === state.day;
    const wg = group("windows", day);
    const windows = dayWindows(day);
    const held = (row) => sel && sel.row === row && sel.mode === "draw";
    // On a phone a stretch is a button too: its times open with − and +, without the hold or a drag.
    const button = (node, row) => {
      if (!phone || !node) return;
      node.setAttribute("role", "button");
      node.tabIndex = 0;
      node.setAttribute("aria-label", `${row.name}, ${clock(row.from)} to ${clock(row.to)}. Change its times`);
      const open = (e) => {
        if (e.type === "keydown" && e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        if (!state.sheet) openSheet(row);
      };
      node.addEventListener("click", open);
      node.addEventListener("keydown", open);
    };
    const grips = (row) => {
      if (held(row)) return;
      put(grip(row, "start", picked), row.from);
      put(grip(row, "end", picked), row.to);
    };
    const gone = (row, cls, label) => {
      const [a, b] = row.was || [minute(row.start.value), minute(row.end.value)];
      if (a === null || b === null) return;
      const node = put(h("div", cls), a, b);
      if (!node) return;
      const restore = h("button", "", "Restore");
      restore.type = "button";
      restore.addEventListener("click", () => {
        row.gone.checked = false;
        changedBy(row.g.day);
      });
      const tag = put(h("span", "tag gone", h("s", "", label), restore), a);
      if (tag && cut.some((s) => s.day === day && s.from === a && s.to - s.from >= 45)) tag.style.setProperty("--at", a + 65);
    };

    // The athlete's windows: the stretches being set, or what the other kinds are set in.
    for (const n of col.querySelectorAll(":scope > .win:not(.tz)")) n.hidden = kind === "hours";
    let hinted = false;
    for (const n of col.querySelectorAll(":scope > .none")) {
      const at = Number(n.style.getPropertyValue("--at"));
      const end = at + Number(n.style.getPropertyValue("--len"));
      const covered = windows.some((w) => w.from < end && at < w.to) || (sel && sel.day === day && sel.a < end && at < sel.b);
      const hint = kind === "windows" && picked && wg && !covered && !hinted && !phone;
      n.hidden = kind !== "windows" || covered || hint;
      if (hint) {
        hinted = true;
        const a = Math.floor(at / 60) * 60;
        const words = h("div", "drawhint", icon("plus"), "Drag here to add a window", h("span", "", n.textContent.trim()));
        put(words, Math.max(a, ...windows.filter((w) => w.to <= at).map((w) => w.to)), end);
      }
    }
    if (kind === "hours") {
      for (const w of windows) put(h("span", "mywin"), w.from, w.to);
    } else if (wg) {
      for (const row of rows(wg)) {
        if (row.removed) {
          if (kind === "windows" && (row.was || !row.isNew)) gone(row, "win gone", row.name);
          continue;
        }
        if (!row.live || (kind === "windows" && bad.has(row.tm) && !sel)) continue;
        const edited = kind === "windows" && !held(row);
        const stretch = put(h("div", edited ? "win ed" : "win"), row.from, row.to);
        if (edited) button(stretch, row);
        if (kind === "blocked") put(h("div", "range can"), row.from, row.to);
        if (!edited) continue;
        grips(row);
        if (row.moved) {
          const [a, b] = row.was;
          const startMoved = row.from !== a;
          const outside = startMoved ? [a, Math.max(a + 1, Math.min(row.from, b))] : [Math.max(row.to, a), b];
          if (outside[1] > outside[0]) put(h("div", "waswin"), outside[0], outside[1]);
          put(h("span", "wasl", `was ${clock(startMoved ? a : b)}`), startMoved ? Math.min(a, row.from) : Math.max(row.to, a));
          if (!phone || sel?.row === row) continue;
        }
        const tag = put(h("span", "tag", row.isNew ? `${row.name} · new` : row.name), row.from);
        if (tag && row.from - from < 20) tag.style.marginTop = "3px";
      }
    }

    // On a phone the widest empty stretch of the day says how one is drawn.
    if (phone && kind === "windows" && wg && !sel) {
      const edges = [from, ...windows.flatMap((w) => [w.from, w.to]).sort((x, y) => x - y), to];
      let gap = null;
      for (let i = 0; i < edges.length; i += 2) if (!gap || edges[i + 1] - edges[i] > gap[1] - gap[0]) gap = [edges[i], edges[i + 1]];
      if (gap && gap[1] - gap[0] >= 180) {
        const words = h("div", "drawhint", icon("plus"), "Hold, then drag, to add a window", h("span", "", "A tap on a window opens its times"));
        put(words, gap[0] + 30, gap[1] - 30);
      }
    }

    // Blocked time.
    const bg = group("blocked", day);
    const outer = windows.length ? [Math.min(...windows.map((w) => w.from)), Math.max(...windows.map((w) => w.to))] : null;
    for (const row of rows(bg)) {
      if (!row.live || held(row)) continue;
      if (kind === "blocked") {
        const block = put(busyBlock("Busy", span(row.from, row.to), phone), row.from, row.to);
        if (block) {
          block.classList.add("ed");
          gripRow.set(block, row);
          button(block, row);
        }
        grips(row);
        continue;
      }
      const within = windows.filter((w) => w.from < row.to && row.from < w.to);
      if (!within.length && kind === "windows") {
        const before = windows.some((w) => w.from >= row.to);
        const moved = rows(wg).some((w) => w.moved && w.was[0] === row.from);
        const lower = moved && row.to - row.from > 45 ? 30 : 0;
        const block = put(busyBlock(before ? `Busy until ${clock(row.to)}` : `Busy from ${clock(row.from)}`), row.from + lower, row.to);
        if (block) block.classList.add("out");
      } else if (outer) {
        const [a, b] = [Math.max(row.from, outer[0]), Math.min(row.to, outer[1])];
        if (b > a) put(busyBlock("Busy", span(a, b), phone), a, b);
      }
    }

    // Other activities.
    for (const row of rows(group("activity", day))) {
      if (!row.live) continue;
      const block = put(activityBlock(row, phone), row.from, row.to);
      if (!block || kind !== "activity") continue;
      gripRow.set(block, row);
      block.classList.add("ed", state.pop === row ? "is-new" : "keep");
      button(block, row);
      if (state.pop === row) block.append(popFor(row, day));
      grips(row);
    }

    // A place's opening hours.
    if (kind === "hours") {
      const sport = `s-${placeOf().sport}`;
      const hg = group("hours", day, state.place);
      if (!hg) for (const [a, b] of placeOf().past[day] || []) put(h("div", `oh ${sport}`), a, b);
      for (const row of rows(hg)) {
        if (row.removed) {
          if (row.was) gone(row, "oh gone", span(...row.was));
          continue;
        }
        if (!row.live) continue;
        button(put(h("div", held(row) ? `oh ${sport}` : `oh ${sport} ed`), row.from, row.to), row);
        grips(row);
        if (row.moved && row.was[0] < row.from) put(h("div", "waswin"), row.was[0], Math.min(row.from, row.was[1]));
        if (row.moved && row.was[1] > row.to) put(h("div", "waswin"), Math.max(row.to, row.was[0]), row.was[1]);
        if (phone) {
          const was = row.moved ? ` · was ${clock(row.was[0] !== row.from ? row.was[0] : row.was[1])}` : "";
          const tag = put(h("span", "tag", `Open ${span(row.from, row.to)}${was}`), row.from);
          if (tag && cut.some((s) => s.day === day && s.from < row.from + 30 && row.from < s.to)) {
            tag.style.setProperty("--at", Math.min(row.to - 30, Math.max(...cut.filter((s) => s.day === day).map((s) => s.to)) + 15));
            tag.style.marginTop = "0";
          }
        }
      }
    }

    // The sessions: dimmed, but the place's own stand out, and one a change leaves nowhere says so.
    for (const ev of col.querySelectorAll(":scope > .ev[data-session]")) {
      const at = Number(ev.dataset.at);
      const s = data.sessions.find((x) => x.day === day && x.from === at);
      const why = cut.find((x) => x.day === day && x.from === at)?.why;
      const here = kind === "hours" && ev.dataset.place === state.place;
      ev.classList.toggle("keep", here);
      ev.classList.toggle("is-cut", Boolean(s && why));
      const words = ev.querySelector(".cut");
      if (!words) continue;
      words.hidden = !(s && why);
      const text = why === "hours" ? (phone ? "Outside the new hours" : "Outside the hours") : "Moves when you save";
      words.lastElementChild.textContent = text;
    }

    // A typed time that can't be, on the grid as well.
    if (!sel) {
      for (const row of rows(group(kind, day, state.place))) {
        const p = bad.get(row.tm);
        if (!p || row.removed || row.from === null || row.to === null || row.to <= row.from) continue;
        const text = p.over ? `Overlaps ${p.over.name === row.name ? "another" : p.over.name}` : "Too short";
        put(h("div", "sel bad", h("span", "tl", text)), row.from, row.to);
      }
    }

    // The one held.
    if (sel && sel.day === day && sel.b >= sel.a) {
      // Under a finger an edge's stretch keeps its own look: the times are in the bubble over the finger.
      const plain = phone && sel.edge && sel.mode === "drag";
      const cls = ["sel", (sel.mode === "rest" || plain) && "rest", sel.mode === "keys" && "rest keys", sel.bad && "bad", sel.stop && `stop ${sel.stop.edge}`, sel.fill && "busyfill"];
      const box = put(h("div", cls.filter(Boolean).join(" ")), sel.a, Math.max(sel.b, sel.a + 1));
      if (box) {
        if (sel.tl && !(phone && !sel.bad)) box.append(h("span", "tl", sel.tl));
        const bubble = says(sel, phone, from);
        if (bubble) box.append(bubble);
      }
    }
  }

  // What the held stretch says: over a finger its times large, beside a pointer a sentence.
  function says(sel, phone, from) {
    if (!sel.says && !sel.title) return null;
    if (phone) {
      if (sel.mode === "keys") return null;
      const big = h("span", `says big${sel.bad || sel.stop ? " no" : ""}${sel.warn ? " warn" : ""}${sel.mode === "draw" || sel.a - from < 120 ? " under" : ""}`);
      big.append(h("strong", "", sel.big || sel.title), sel.small || sel.says || "");
      return big;
    }
    const below = sel.stop || sel.mode === "draw" || sel.a - from < 200;
    const left = sel.mode === "draw" ? sel.day === 6 : sel.day >= 3;
    const bubble = h("span", `says wide${below && sel.mode !== "keys" ? " below" : ""}${left ? " left" : ""}${sel.warn ? " warn" : ""}`);
    if (sel.stop) bubble.style.top = "8px";
    if (sel.title) bubble.append(h("b", sel.mode === "keys" ? "plain" : "", sel.icon ? icon(sel.icon) : null, sel.title));
    if (sel.says) bubble.append(sel.says);
    if (sel.mode === "keys") {
      const what = WHAT[sel.row.g.kind];
      const keys = h("span", "keys", kbd("↑"), " ", kbd("↓"), " 15 minutes", h("br"), kbd("Page Up"), " ", kbd("Page Down"), " 1 hour", h("br"));
      keys.append(kbd("Delete"), ` removes the ${what}`, h("br"), kbd("Esc"), " puts it back");
      bubble.append(keys);
    }
    return bubble;
  }

  function popFor(row, day) {
    const pop = h("span", `pop${day < 2 ? " right" : ""}`);
    const id = "times-which";
    const label = h("label", "", "Which activity?");
    label.htmlFor = id;
    const pick = h("select", "select");
    pick.id = id;
    for (const a of data.activities) pick.append(new Option(`${a.name} · ${a.minutes} min`, a.id, false, a.id === row.named.value));
    pick.addEventListener("change", () => {
      const a = data.activities.find((x) => x.id === pick.value);
      row.named.value = a.id;
      row.set(Math.min(row.from, 24 * 60 - 1 - a.minutes), Math.min(row.from, 24 * 60 - 1 - a.minutes) + a.minutes);
      render();
      document.getElementById(id)?.focus();
    });
    const add = h("button", "btn btn-sm btn-primary", "Add for this week");
    const cancel = h("button", "btn btn-sm", "Cancel");
    add.type = cancel.type = "button";
    add.addEventListener("click", () => {
      state.pop = null;
      changedBy(day, `${row.name} added on ${dayName(day)}, ${span(row.from, row.to)}.`);
    });
    cancel.addEventListener("click", () => {
      state.pop = null;
      row.tm.remove();
      changedBy(day, "Not added.");
    });
    for (const n of [pick, add, cancel]) n.addEventListener("pointerdown", (e) => e.stopPropagation());
    pop.addEventListener("pointerdown", (e) => e.stopPropagation());
    const words = `${dayName(day)} ${span(row.from, row.to)}. As long as it usually is: drag its lower edge for another length.`;
    pop.append(label, pick, h("span", "muted", words), h("span", "acts", add, cancel));
    return pop;
  }

  function drawFlags() {
    for (const grid of grids) {
      for (const n of grid.querySelectorAll(".axis > .flag.tz")) n.remove();
      const asked = state.pop?.tm.isConnected && [{ at: state.pop.from }, { at: state.pop.to, cls: "end" }];
      const flags = state.sel?.flags || asked || typedFlags();
      for (const axis of grid.querySelectorAll(".axis")) {
        const band = axis.closest(".band");
        for (const f of flags) {
          if (f.at < Number(band.dataset.from) || f.at > Number(band.dataset.to)) continue;
          const flag = h("span", `flag tz ${f.cls || ""}`, clock(f.at));
          flag.style.setProperty("--at", f.at);
          axis.append(flag);
        }
      }
    }
  }
  let badNow = new Map();
  function typedFlags() {
    const out = [];
    for (const row of rows(group(state.kind, state.day, state.place))) {
      const p = badNow.get(row.tm);
      const at = p && (p.field === "end" ? row.to : row.from);
      if (p && at !== null && at !== undefined) out.push({ at, cls: "bad" });
    }
    return out;
  }

  // ---------- The bar: what each row says, the count, Save, the days, the hints ----------
  const changedGroups = () => groups.filter((g) => rows(g).some((r) => r.changed));
  function headOf(day) {
    const g = group(state.kind, day, state.place);
    if (!g) return null; // over or away: as the page says
    const n = liveRows(g).length;
    if (rows(g).some((r) => r.changed)) {
      if (state.kind === "hours" && !n) return { text: `${placeOf().name} closed`, icon: "edit", cls: "shut" };
      return { text: "Changed", icon: "edit", cls: "chg" };
    }
    if (state.kind === "windows") return { text: n ? `${n} window${n === 1 ? "" : "s"}` : "No windows" };
    if (state.kind === "blocked") return { text: n ? `${n} blocked` : "Nothing blocked" };
    if (state.kind === "activity") return { text: liveRows(g).map((r) => r.name).join(", ") || "Nothing else" };
    if (n === 1 && liveRows(g)[0].from === 0 && liveRows(g)[0].to === 24 * 60 - 1) return { text: "Open any time" };
    return { text: n ? `Open ${liveRows(g).map((r) => clock(r.from)).join(", ")}` : "Closed" };
  }
  const HINT_ICONS = { info: "info", saving: "refresh", warn: "alert" };
  function bar(bad, cut) {
    // Each row: marked, and what it says under its fields.
    for (const g of groups) {
      const all = rows(g);
      if (g.kind === "hours") g.el.toggleAttribute("data-closed", !all.some((r) => !r.removed));
      for (const r of all) {
        const p = bad.get(r.tm);
        r.tm.classList.toggle("bad", Boolean(p));
        r.tm.classList.toggle("changed", !p && !r.removed && (r.isNew || r.moved));
        for (const f of [r.start, r.end, r.named]) {
          if (!f || f.type === "hidden") continue;
          const wrong = Boolean(p) && f.name.endsWith(`_${p.field}`);
          f.classList.toggle("invalid", wrong);
          if (wrong) f.setAttribute("aria-invalid", "true");
          else f.removeAttribute("aria-invalid");
        }
        const note = r.tm.querySelector(".note");
        const usual = r.tm.dataset.usual;
        const text = p ? p.message : r.isNew ? "New · this week only" : usual && r.live && usual !== span(r.from, r.to) ? `Usually ${usual}` : "";
        note.hidden = !text;
        note.replaceChildren(...(p ? [icon("alert"), " "] : []), text);
        const label = g.kind === "windows" ? r.name : null;
        if (label) {
          r.start.setAttribute("aria-label", `${label} from`);
          r.end.setAttribute("aria-label", `${label} to`);
        }
        r.gone.setAttribute("aria-label", `Remove ${g.kind === "hours" ? "these hours" : r.name}, ${r.start.value} to ${r.end.value}`);
      }
    }
    // The count and Save.
    const changed = changedGroups();
    const days = [...new Set(changed.map((g) => g.day))].sort();
    const count = bad.size ? `Fix ${bad.size} time${bad.size === 1 ? "" : "s"} to save` : days.length ? `${days.length} day${days.length === 1 ? "" : "s"} changed` : "No changes yet";
    const off = Boolean(bad.size) || !days.length;
    for (const id of ["times-count", "times-count-phone"]) {
      const n = document.getElementById(id);
      n.textContent = count;
      n.classList.toggle("bad", Boolean(bad.size));
    }
    for (const b of document.querySelectorAll("button[name='save'][form='times-form'], #times-form button[name='save']")) {
      b.classList.toggle("off", off);
      if (off) b.setAttribute("aria-disabled", "true");
      else b.removeAttribute("aria-disabled");
    }
    const place = state.kind === "hours" && changed.some((g) => g.kind === "hours") ? `${placeOf().name} · ` : "";
    document.getElementById("times-what-phone").textContent = days.length ? place + days.map(dayName).join(", ") : "This week only";

    // The days: what each has of this kind, and which one the bar shows.
    for (const head of document.querySelectorAll(".tg.editing .dh[data-day]")) {
      const day = Number(head.dataset.day);
      head.classList.toggle("picked", day === state.day);
      const says = headOf(day);
      if (!says) continue;
      const wx = head.querySelector(".wx");
      wx.className = `wx${says.cls ? ` ${says.cls}` : ""}`;
      wx.replaceChildren(...(says.icon ? [icon(says.icon)] : []), says.text);
    }
    for (const side of document.querySelectorAll(".hour-day .day-side")) {
      const day = Number(side.closest(".hour-day").dataset.day);
      const g = group(state.kind, day, state.place);
      if (state.drag?.type === "draw") continue;
      const isChanged = rows(g).some((r) => r.changed);
      const spans = liveRows(g).map((r) => span(r.from, r.to)).join(" · ");
      side.textContent = isChanged ? (state.kind === "hours" ? `${placeOf().name} · changed` : "Changed") : spans || (g ? "Nothing here" : "");
    }

    // Same windows on: once the day's windows changed, and nothing is held.
    const same = form.querySelector(".same");
    const held = state.sel && state.sel.mode !== "typed";
    same.hidden = !(state.kind === "windows" && !held && !bad.size && rows(group("windows", state.day)).some((r) => r.changed));
    for (const chip of same.querySelectorAll("label.chip")) {
      const own = Number(chip.dataset.day) === state.day;
      const box = chip.querySelector("input");
      box.disabled = own;
      if (own) box.checked = false;
      if (own) chip.setAttribute("aria-checked", "true");
      else chip.removeAttribute("aria-checked");
      chip.toggleAttribute("aria-disabled", own);
    }

    // One line under the fields: how to, what a refusal means, the keys, or what saving does.
    const here = cut.filter((s) => (state.kind === "hours" ? s.place === state.place && (s.why === "hours" || s.why === "closed") : s.why === "window" || s.why === "blocked"));
    let hint = state.kind;
    let words = "";
    if (bad.size) hint = "typed";
    else if (state.sel?.mode === "keys") hint = "keys";
    else if (state.kind === "windows" && held) hint = "";
    else if (here.length) {
      hint = "warn";
      const named = here.map((s) => `${s.name} (${data.short[s.day]} ${clock(s.from)})`).join(", ");
      const [it, has] = here.length === 1 ? ["it", "has"] : ["them", "have"];
      if (state.kind === "hours") {
        const list = here.map((s) => `${s.name}, ${dayName(s.day)} ${clock(s.from)}`).join("; ");
        words = `${here.length} session${here.length === 1 ? " is" : "s are"} outside ${placeOf().the}'s new hours: ${list}. Saving re-plans the week and moves ${it}.`;
      } else if (here.every((s) => s.why === "blocked")) words = `${named} ${here.length === 1 ? "is" : "are"} in the blocked time: saving re-plans the week and moves ${it}.`;
      else words = `${named} ${has} no window any more: saving re-plans the week and moves ${it}.`;
    } else if (state.kind === "windows" && changed.some((g) => g.kind === "windows")) {
      hint = "saving";
      const ds = [...new Set(changed.filter((g) => g.kind === "windows").map((g) => g.day))];
      const week = form.dataset.week;
      words = ds.length === 1 ? `Saving re-plans week ${week} around ${dayName(ds[0])}'s windows. It is one change, with one Undo.` : `Saving re-plans week ${week} around the windows of ${ds.length} days. Each day is its own change, with its own Undo.`;
    }
    for (const p of form.querySelectorAll(".eb-hint")) {
      const key = p.dataset.hint;
      p.hidden = key !== hint;
      if (key !== hint) continue;
      if (words) p.lastElementChild.textContent = words;
      else if (data.hints[key]) {
        p.lastElementChild.innerHTML = data.hints[key]
          .replace("{the}", state.place ? placeOf().the : "the place")
          .replaceAll("{add}", data.add[state.kind])
          .replace("{things}", data.things[state.kind]);
      }
      const example = p.querySelector("[data-example]");
      if (example && state.sel?.mode === "keys") example.textContent = `${state.sel.row.name} ${state.sel.edge === "start" ? "starts" : "ends"}, ${clock(state.sel.edge === "start" ? state.sel.a : state.sel.b)}`;
    }
    const warn = form.querySelector("[data-hint='phone-warn']");
    warn.hidden = !here.length;
    form.querySelector(".pg-hint").hidden = Boolean(here.length);
    if (here.length) {
      const one = here.length === 1;
      warn.querySelector("strong").textContent = `${here.length} session${one ? " is" : "s are"} outside the new ${state.kind === "hours" ? "hours" : "times"}`;
      warn.querySelector("strong").nextElementSibling.textContent = `${here.map((s) => `${s.name}, ${data.short[s.day]} ${clock(s.from)}`).join("; ")}. ${one ? "It moves" : "They move"} when you save.`;
    }
  }

  function render() {
    drawing = true;
    const focused = document.activeElement?.classList?.contains("grip") ? document.activeElement : null;
    const keep = focused && { row: gripRow.get(focused), edge: focused.dataset.edge, grid: focused.closest(".hg") };
    // While a stretch is dragged, the grid stays where it is under the pointer, whatever the bar above it gains.
    const still = state.drag?.band;
    const top = still?.getBoundingClientRect().top;
    badNow = problems();
    const cut = cutNow();
    for (const grid of grids) for (const col of grid.querySelectorAll(".col[data-day]")) drawColumn(grid, col, cut, badNow);
    drawFlags();
    bar(badNow, cut);
    // Under a finger, where the tabs are: what letting go does.
    let dock = document.getElementById("times-dock");
    if (state.drag && narrow.matches) {
      if (!dock) {
        dock = h("div", "dockwrap phone-only", h("p", "dockmsg"));
        dock.id = "times-dock";
        document.body.append(dock);
      }
      dock.firstChild.textContent = state.drag.type === "draw" ? "Drag down to where it ends, then let go" : "Let go to set it. Save is after.";
    } else dock?.remove();
    if (still) {
      window.scrollBy(0, still.getBoundingClientRect().top - top);
      // At the top of the page there is nothing to scroll back: the drag counts from where the grid was.
      state.drag.shift = (state.drag.shift || 0) + still.getBoundingClientRect().top - top;
    }
    if (keep?.row?.tm.isConnected) {
      const again = [...keep.grid.querySelectorAll(".grip")].find((g) => gripRow.get(g) === keep.row && g.dataset.edge === keep.edge);
      again?.focus({ preventScroll: true });
    }
    drawing = false;
  }
  // After a change by hand: the day it is on is the day shown, nothing is held, and it is said.
  function changedBy(day, words) {
    state.sel = null;
    if (day !== state.day) pick({ day });
    else render();
    if (words) say(words);
  }

  // ---------- Which kind, day and place ----------
  function pick({ kind = state.kind, day = state.day, place = state.place }) {
    if (!group(kind, day, place) && !groups.some((g) => g.day === day)) return;
    Object.assign(state, { kind, day, place, sel: null });
    if (state.pop && (state.pop.g.kind !== kind || state.pop.g.day !== day)) state.pop = null;
    form.elements.kind.value = kind;
    form.elements.place.value = place;
    form.elements.day.value = day;
    form.dataset.kind = kind;
    for (const b of form.querySelectorAll("[name='show_kind']")) b.setAttribute("aria-checked", String(b.value === kind));
    for (const b of form.querySelectorAll("[name='show_place']")) b.setAttribute("aria-checked", String(b.value === place));
    form.querySelector(".places").hidden = kind !== "hours";
    for (const g of groups) g.el.hidden = g !== group(kind, day, place);
    const of = { windows: "windows", blocked: "blocked time", activity: "other activities", hours: `${place ? placeOf().name.toLowerCase() : ""} hours` };
    form.querySelector(".times").setAttribute("aria-label", `${dayName(day)}'s ${of[kind]}`);
    for (const n of document.querySelectorAll(".times-legend [data-for]")) n.hidden = n.dataset.for !== kind;
    for (const n of form.querySelectorAll("[data-tap]")) n.textContent = data.tap[kind];
    const words = document.querySelector(".times-legend .open-words");
    if (words && place) {
      words.textContent = `${placeOf().the} is open`;
      words.previousElementSibling.style.setProperty("--c", `var(--${placeOf().sport})`);
    }
    for (const d of document.querySelectorAll(".hour-days > .hour-day")) d.hidden = Number(d.dataset.day) !== day;
    for (const a of document.querySelectorAll("nav.strip [data-times-day]")) {
      if (Number(a.dataset.timesDay) === day) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    }
    const url = new URL(location.href);
    url.searchParams.set("times", kind);
    url.searchParams.set("day", day);
    if (place) url.searchParams.set("place", place);
    history.replaceState(null, "", url);
    render();
  }

  // ---------- Setting a stretch: the rules a drag, a key and a step share ----------
  // How far an edge can go: to the stretch beside it (they may touch), and inside the window for blocked time.
  function bounds(row, edge) {
    const g = row.g;
    let [lo, hi] = [0, LAST + STEP - 1 > 24 * 60 - 1 ? LAST : LAST];
    let [below, above] = [null, null]; // what stops it: the stretch before, the one after
    if (g.kind === "activity") return { lo, hi, below, above };
    const others = liveRows(g).filter((r) => r !== row);
    if (g.kind === "blocked") {
      const w = windowsOf(g.day).find((x) => x.from < row.to && row.from < x.to) || windowsOf(g.day).find((x) => x.from <= row.from && row.from <= x.to);
      if (w) [lo, hi, below, above] = [w.from, w.to, { window: w, edge: "start" }, { window: w, edge: "end" }];
    }
    for (const o of others) {
      if (o.to <= row.from && o.to >= lo) [lo, below] = [o.to, { row: o }];
      if (o.from >= row.to && o.from <= hi) [hi, above] = [o.from, { row: o }];
    }
    return edge === "start" ? { lo, hi: row.to, below, above: null } : { lo: row.from, hi, below: null, above };
  }
  function stopWords(row, edge, by, at) {
    const kind = row.g.kind;
    const title = `Stops at ${clock(at)}`;
    if (by.window) return { title, says: `The ${by.window.name.toLowerCase()} window ${by.edge === "start" ? "starts" : "ends"} there. Blocked time stays inside a window: change the window on Windows.` };
    if (kind === "windows") {
      const [other, own] = [by.row.name, row.name];
      const says = edge === "start" ? `${other} ends there, and two windows can't overlap. Shorten ${other} first to start ${own} earlier.` : `${other} starts there, and two windows can't overlap. Move ${other} first to end ${own} later.`;
      return { title, says };
    }
    if (kind === "hours") return { title, says: `${placeOf().the.replace(/^./, (c) => c.toUpperCase())} is already open ${edge === "start" ? "until" : "from"} then: the two would be one.` };
    return { title, says: "Other blocked time is there." };
  }
  // What a set stretch says of the sessions and blocked time it touches.
  function consequence(row, edge) {
    const g = row.g;
    const day = g.day;
    const at = edge === "start" ? row.from : row.to;
    if (g.kind === "hours") {
      const hit = cutNow().filter((s) => s.day === day && s.place === g.place);
      if (hit.length) {
        const s = hit[0];
        const title = hit.length === 1 ? "Cuts a session" : `Cuts ${hit.length} sessions`;
        return { warn: true, icon: "alert", title, says: `${s.name} is at ${span(s.from, s.to)}. You can still set this: it moves when you save.`, small: `${s.name} moves when you save` };
      }
      const says = `${data.places[g.place].name} ${edge === "end" ? "closes" : "opens"} at ${clock(at)} on ${dayName(day)}.`;
      return { says, small: "No session is cut" };
    }
    if (g.kind === "blocked") {
      const w = windowsOf(day).find((x) => x.from < row.to && row.from < x.to);
      const left = w ? [[w.from, row.from], [row.to, w.to]].filter(([a, b]) => b > a).map(([a, b]) => span(a, b)) : [];
      const keeps = !w ? "" : left.length ? ` The ${w.name.toLowerCase()} keeps ${left.join(" and ")}.` : ` Nothing is left of the ${w.name.toLowerCase()}.`;
      return { says: `Busy on ${dayName(day)} ${span(row.from, row.to)}.${keeps}`, small: `Busy on ${dayName(day)} · ${long(row.to - row.from)}` };
    }
    if (g.kind === "activity") return { says: `${row.name} on ${dayName(day)} ${span(row.from, row.to)}.`, small: `${dayName(day)} · ${long(row.to - row.from)}` };
    const parts = [`${row.name} ${edge === "end" ? "ends" : "starts"} at ${clock(at)}.`];
    const [a, b] = row.was || [row.from, row.to];
    const held = data.sessions.filter((s) => s.day === day && a <= s.from && s.to <= b);
    const out = held.filter((s) => s.from < row.from || s.to > row.to);
    const fits = held.filter((s) => !out.includes(s));
    let small = "";
    if (out.length) {
      small = `${shortName(out[0].name)} at ${clock(out[0].from)} moves when you save`;
      parts.push(`${out.map((s) => `${shortName(s.name)} at ${clock(s.from)}`).join(" and ")} no longer fit${out.length === 1 ? "s" : ""}: ${out.length === 1 ? "it moves" : "they move"} when you save.`);
    } else if (fits.length) {
      small = `${shortName(fits[0].name)} at ${clock(fits[0].from)} still fits`;
      parts.push(fits.length === 1 ? `${small}.` : "Its sessions still fit.");
    }
    const loose = liveRows(group("blocked", day)).find((r) => !windowsOf(day).some((w) => w.from < r.to && r.from < w.to));
    if (loose) parts.push(`The busy time ${loose.to <= row.from ? "before" : "after"} it is no longer needed.`);
    return { says: parts.join(" "), small, warn: out.length > 0 };
  }
  // The stretch as it rests after being set, with what it says.
  function rest(row, edge, mode = "rest") {
    const c = consequence(row, edge);
    const len = row.to - row.from;
    const flags = edge ? [{ at: edge === "start" ? row.from : row.to }] : [{ at: row.from }, { at: row.to, cls: "end" }];
    const tl = row.g.kind === "hours" && edge ? span(row.from, row.to) : `${span(row.from, row.to)} · ${long(len)}`;
    state.sel = { row, edge, mode, day: row.g.day, a: row.from, b: row.to, tl, flags, ...c, big: `${row.g.kind === "hours" ? "Open" : row.name} ${span(row.from, row.to)}` };
    if (row.g.kind === "blocked" || row.g.kind === "activity") state.sel.tl = "";
    say(c.says);
  }
  // An edge moved to a minute, as far as it can go. Returns what stopped it, if anything did.
  function moveEdge(row, edge, to) {
    const { lo, hi, below, above } = bounds(row, edge);
    const at = Math.max(lo, Math.min(hi, to));
    const stopped = to < lo && below ? below : to > hi && above ? above : null;
    if (edge === "start") row.set(at, row.to);
    else row.set(row.from, at);
    return stopped && { by: stopped, at };
  }
  // A step by a key or a − + press: never shorter than the stretch can be.
  function step(row, edge, by) {
    const least = data.shortest[row.g.kind];
    const now = edge === "start" ? row.from : row.to;
    let to = now + by;
    if (edge === "start") to = Math.min(to, row.to - least);
    else to = Math.max(to, row.from + least);
    to = Math.max(0, Math.min(24 * 60 - 1, to));
    const stopped = moveEdge(row, edge, to);
    return stopped;
  }

  // ---------- Dragging ----------
  function at(e, band) {
    const box = band.getBoundingClientRect();
    const [from, to] = [Number(band.dataset.from), Number(band.dataset.to)];
    return from + ((e.clientY - box.top + (state.drag?.shift || 0)) / box.height) * (to - from);
  }
  // The grid grows by an hour when a drag reaches its top or bottom.
  function grow(m) {
    for (const grid of grids) {
      for (const band of grid.querySelectorAll(".band")) {
        let [from, to] = [Number(band.dataset.from), Number(band.dataset.to)];
        const axis = band.querySelector(".axis");
        const hour = (minuteAt, first) => {
          const label = h("span", "h", clock(minuteAt));
          label.style.setProperty("--at", minuteAt);
          if (first) axis.prepend(label);
          else axis.append(label);
        };
        if (m < from && from > 0) {
          from -= 60;
          hour(from, true);
        } else if (m > to && to < 24 * 60) {
          hour(to + 60 <= 24 * 60 - 60 ? to + 60 : 24 * 60, false);
          to += 60;
        } else continue;
        band.dataset.from = from;
        band.dataset.to = to;
        band.style.setProperty("--from", from);
        band.style.setProperty("--to", to);
        for (const over of band.querySelectorAll(".over")) {
          over.style.setProperty("--at", from);
          over.style.setProperty("--len", to - from);
        }
      }
    }
  }
  function guessName(day, a, b, but) {
    const used = new Set(windowsOf(day).filter((w) => w.row !== but).map((w) => w.name));
    const share = new Map();
    for (const [d, list] of data.windows.entries()) {
      if (d === day) continue;
      for (const w of list) {
        const both = Math.min(b, w.to) - Math.max(a, w.from);
        if (both > 0 && !used.has(w.name)) share.set(w.name, (share.get(w.name) || 0) + both);
      }
    }
    const like = [...share.entries()].sort((x, y) => y[1] - x[1])[0];
    if (like) return { name: like[0], like: true };
    const base = "Window";
    let name = base;
    for (let n = 2; used.has(name); n++) name = `${base} ${n}`;
    return { name, like: false };
  }
  // Where a new stretch of this kind can start on a day: [lo, hi] around a minute, or null.
  function room(kind, day, m) {
    const g = group(kind, day, state.place);
    if (!g) return null;
    if (kind === "activity") return [0, 24 * 60 - 1];
    let [lo, hi] = [0, LAST];
    if (kind === "blocked") {
      const w = windowsOf(day).find((x) => x.from <= m && m < x.to);
      if (!w) return null;
      [lo, hi] = [w.from, w.to];
    }
    for (const r of liveRows(g)) {
      if (r.from <= m && m < r.to) return null;
      if (r.to <= m) lo = Math.max(lo, r.to);
      if (r.from > m) hi = Math.min(hi, r.from);
    }
    return [lo, hi];
  }

  function startDraw(day, band, m) {
    const kind = state.kind;
    const anchor = Math.floor(m / STEP) * STEP;
    const space = room(kind, day, m);
    if (!space) return null;
    if (kind === "activity") {
      if (!data.activities.length) return null;
      const a = data.activities[0];
      const from = Math.min(anchor, 24 * 60 - 1 - a.minutes);
      const row = newRow(group("activity", day), from, from + a.minutes, a.id);
      state.pop = row;
      return { type: "move", row, band, grab: 0, day, fresh: true, moved: true };
    }
    return { type: "draw", kind, day, band, anchor, space, row: null, moved: false };
  }
  function dragTo(e) {
    const d = state.drag;
    let m = at(e, d.band);
    if (m < Number(d.band.dataset.from) || m > Number(d.band.dataset.to)) grow(m);
    m = Math.max(Number(d.band.dataset.from), Math.min(Number(d.band.dataset.to), m));
    d.moved = true;
    if (d.type === "draw") {
      const to = Math.max(d.space[0], Math.min(d.space[1], snap(m)));
      const [a, b] = [Math.min(d.anchor, to), Math.max(d.anchor, to)];
      const least = data.shortest[d.kind];
      const short = b - a < least;
      if (short && d.row) {
        d.row.tm.remove();
        d.row = null;
      } else if (!short && !d.row) {
        d.row = newRow(group(d.kind, d.day, state.place), a, b, d.kind === "windows" ? guessName(d.day, a, b).name : undefined);
      } else if (!short) d.row.set(a, b);
      const flags = [{ at: a, cls: short ? "bad" : "" }, { at: b, cls: "end" }];
      const sel = { row: d.row, mode: "draw", day: d.day, a, b, flags, fill: d.kind === "blocked" };
      if (short) {
        Object.assign(sel, { bad: true, tl: span(a, b), icon: "blocked", title: "Too short", says: `${SHORT[d.kind]} Keep dragging, or let go and nothing is added.`, small: SHORT[d.kind] });
      } else if (d.kind === "windows") {
        const guess = guessName(d.day, a, b, d.row);
        d.row.named.value = guess.name;
        const how = guess.like ? `It is named ${d.row.name}, like your other days' window at this time.` : `It is named ${d.row.name}: its field above takes another name.`;
        Object.assign(sel, { tl: `${span(a, b)} · ${long(b - a)}`, says: `Let go to add this window on ${dayName(d.day)}. ${how}`, big: span(a, b), small: `New window on ${dayName(d.day)} · ${long(b - a)}` });
      } else if (d.kind === "blocked") {
        Object.assign(sel, { tl: `${span(a, b)} · ${long(b - a)}`, ...consequence(d.row), big: span(a, b) });
      } else {
        Object.assign(sel, { tl: `${span(a, b)} · ${long(b - a)}`, says: `Let go to add these hours at ${placeOf().the} on ${dayName(d.day)}.`, big: span(a, b), small: `${placeOf().name} open on ${dayName(d.day)} · ${long(b - a)}` });
      }
      state.sel = sel;
    } else if (d.type === "edge") {
      const row = d.row;
      const stopped = moveEdge(row, d.edge, snap(m));
      const len = row.to - row.from;
      const least = data.shortest[row.g.kind];
      const edgeAt = d.edge === "start" ? row.from : row.to;
      const sel = { row, edge: d.edge, mode: "drag", day: row.g.day, a: row.from, b: row.to, flags: [{ at: edgeAt }] };
      if (stopped) {
        Object.assign(sel, { mode: "rest", stop: { edge: d.edge }, icon: "blocked", flags: [{ at: edgeAt, cls: "bad" }], ...stopWords(row, d.edge, stopped.by, stopped.at) });
        sel.small = sel.says.split(".")[0];
      } else if (len === 0) {
        Object.assign(sel, { bad: true, title: `Let go to remove ${row.g.kind === "hours" ? "these hours" : row.name}`, says: "Restore brings it back until you save.", flags: [{ at: edgeAt, cls: "bad" }] });
      } else if (len < least) {
        Object.assign(sel, { bad: true, tl: span(row.from, row.to), icon: "blocked", title: "Too short", says: `${SHORT[row.g.kind]} Keep dragging, or let go and it goes back.`, flags: [{ at: edgeAt, cls: "bad" }] });
      } else {
        rest(row, d.edge, "drag");
        return;
      }
      state.sel = sel;
    } else {
      // A block or an activity moved whole: to another time, and an activity to another day.
      const row = d.row;
      const len = row.to - row.from;
      let from = snap(m - d.grab);
      if (row.g.kind === "blocked") {
        const w = d.window;
        from = Math.max(w ? w.from : 0, Math.min((w ? w.to : 24 * 60 - 1) - len, from));
        const hit = liveRows(row.g).find((o) => o !== row && o.from < from + len && from < o.to);
        if (hit) return;
      } else {
        from = Math.max(0, Math.min(24 * 60 - 1 - len, from));
        const col = document.elementsFromPoint(e.clientX, e.clientY).find((n) => n.classList?.contains("col") && n.closest(".hg") === d.band.closest(".hg"));
        const day = col ? Number(col.dataset.day) : row.g.day;
        if (day !== row.g.day && group("activity", day)) {
          const next = newRow(group("activity", day), from, from + len, row.named.value);
          if (state.pop === row) state.pop = next;
          remove(row);
          d.row = next;
          state.day = day;
          form.elements.day.value = day;
          for (const g of groups) g.el.hidden = g !== group(state.kind, day, state.place);
        }
      }
      d.row.set(from, from + len);
      rest(d.row, null, "drag");
      state.sel.flags = [{ at: from }, { at: from + len, cls: "end" }];
    }
  }
  function endDrag(cancelled) {
    const d = state.drag;
    state.drag = null;
    for (const grid of grids) grid.classList.remove("is-setting");
    if (!d) return;
    if (cancelled || !d.moved) {
      if (d.type === "draw" && d.row) d.row.tm.remove();
      if (d.type !== "draw" && d.before) d.row.set(...d.before);
      state.sel = null;
      render();
      if (!cancelled && d.type !== "draw" && d.touch) openSheet(d.row);
      return;
    }
    if (d.type === "draw") {
      if (!d.row) {
        state.sel = null;
        say("Too short: nothing added.");
      } else {
        rest(d.row, null);
        Object.assign(state.sel, { mode: "rest", fill: false });
        if (d.kind === "windows") state.sel.says = `${d.row.name} added on ${dayName(d.day)}, ${span(d.row.from, d.row.to)}. Its name can change in its field above.`;
        say(state.sel.says);
      }
    } else if (d.type === "edge") {
      const row = d.row;
      const len = row.to - row.from;
      if (len === 0) {
        row.set(...d.before);
        remove(row);
        state.sel = null;
        say(`${row.name} removed on ${dayName(row.g.day)}. Restore brings it back.`);
      } else if (len < data.shortest[row.g.kind]) {
        row.set(...d.before);
        state.sel = null;
        say("Too short: it is as it was.");
      } else if (!state.sel?.stop) rest(row, d.edge);
    } else if (state.pop !== d.row) rest(d.row, null);
    else state.sel = null;
    // On a phone the bubble is over the finger, and goes with it.
    if (narrow.matches && state.sel) {
      say(state.sel.says || "");
      state.sel = null;
    }
    render();
  }

  let holding = null;
  function pressed(e) {
    if (e.button || state.drag || state.sheet) return;
    const grid = e.target.closest(".hg.editing");
    const col = e.target.closest(".col[data-day]");
    if (!grid || !col || e.target.closest(".pop, .tag.gone")) return;
    const day = Number(col.dataset.day);
    const band = col.closest(".band");
    const touch = e.pointerType === "touch";
    const begin = (drag) => {
      state.drag = { ...drag, touch };
      grid.classList.add("is-setting");
      if (day !== state.day) pick({ day });
    };
    const handle = e.target.closest(".grip");
    if (handle) {
      const row = gripRow.get(handle);
      e.preventDefault();
      begin({ type: "edge", row, edge: handle.dataset.edge, band, before: [row.from, row.to], moved: false });
      if (!touch && !narrow.matches) handle.focus({ preventScroll: true });
      return;
    }
    const block = e.target.closest(".busy.ed, .ev.ed");
    if (block && gripRow.get(block)) {
      const row = gripRow.get(block);
      e.preventDefault();
      const window = row.g.kind === "blocked" ? windowsOf(day).find((x) => x.from < row.to && row.from < x.to) : null;
      begin({ type: "move", row, band, grab: at(e, band) - row.from, before: [row.from, row.to], window, moved: false });
      return;
    }
    if (touch && (state.kind === "windows" || state.kind === "hours")) {
      // A tap on a stretch opens its times with − and +.
      const m = at(e, band);
      const row = rows(group(state.kind, day, state.place)).find((r) => r.live && r.from <= m && m <= r.to);
      if (row) holding = { tap: row, x: e.clientX, y: e.clientY };
    }
    if (!group(state.kind, day, state.place) || e.target.closest(".ev[data-session]")?.classList.contains("keep")) return;
    const m = at(e, band);
    const start = () => {
      const drag = startDraw(day, band, m);
      if (!drag) return false;
      state.pop = drag.fresh ? state.pop : null;
      begin(drag);
      if (drag.fresh) render();
      return true;
    };
    if (!touch) {
      if (room(state.kind, day, m)) e.preventDefault();
      if (!start() && state.sel) {
        state.sel = null;
        render();
      }
      return;
    }
    // Under a finger: held still for a third of a second it draws; moved sooner, the page scrolls.
    if (!room(state.kind, day, m)) return;
    holding = {
      ...holding,
      x: e.clientX,
      y: e.clientY,
      timer: setTimeout(() => {
        const tap = holding?.tap;
        holding = null;
        if (!tap && start()) {
          const a = Math.floor(m / STEP) * STEP;
          state.sel = { mode: "draw", day, a, b: a, flags: [{ at: a }], big: clock(a), small: "Drag down to where it ends, then let go", title: clock(a) };
          render();
        }
      }, HOLD),
    };
  }
  document.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".hg.editing")) pressed(e);
    else if (state.sel && !e.target.closest(".sheet-layer")) {
      state.sel = null;
      render();
    }
  });
  window.addEventListener("pointermove", (e) => {
    if (holding && Math.hypot(e.clientX - holding.x, e.clientY - holding.y) > 8) {
      clearTimeout(holding.timer);
      holding = null;
    }
    if (!state.drag) return;
    e.preventDefault();
    dragTo(e);
    render();
  });
  window.addEventListener("pointerup", () => {
    if (holding) {
      clearTimeout(holding.timer);
      const tap = holding.tap;
      holding = null;
      if (tap && !state.drag) openSheet(tap);
    }
    if (state.drag) endDrag(false);
  });
  window.addEventListener("pointercancel", () => {
    if (holding) clearTimeout(holding.timer);
    holding = null;
    if (state.drag) endDrag(true);
  });
  // A finger that drags a stretch doesn't scroll the page.
  document.addEventListener("touchmove", (e) => state.drag && e.cancelable && e.preventDefault(), { passive: false });
  document.addEventListener("contextmenu", (e) => (state.drag || holding) && e.preventDefault());

  // ---------- The keyboard: each edge is a slider ----------
  let origin = null; // what Escape puts back: the stretch as it was when its edge took focus
  document.addEventListener("focusin", (e) => {
    if (drawing || state.drag || !e.target.classList?.contains("grip")) return;
    const row = gripRow.get(e.target);
    if (!row) return;
    const edge = e.target.dataset.edge;
    if (!origin || origin.row.tm !== row.tm) origin = { row, from: row.from, to: row.to };
    if (state.sel?.row === row && state.sel.edge === edge && state.sel.mode !== "drag") return;
    if (!e.target.matches(":focus-visible")) return;
    keysOn(row, edge);
    render();
  });
  document.addEventListener("focusout", (e) => {
    if (drawing || !e.target.classList?.contains("grip") || state.sel?.mode !== "keys") return;
    setTimeout(() => {
      if (document.activeElement?.classList?.contains("grip") || state.sel?.mode !== "keys") return;
      state.sel = null;
      render();
    });
  });
  function keysOn(row, edge, stopped) {
    const edgeAt = edge === "start" ? row.from : row.to;
    const title = `${row.name} ${edge === "start" ? "starts" : "ends"} ${clock(edgeAt)}`;
    state.sel = { row, edge, mode: "keys", day: row.g.day, a: edgeAt, b: edgeAt, title, flags: [{ at: edgeAt, cls: stopped ? "bad" : "" }] };
    say(stopped ? `${title}. ${stopWords(row, edge, stopped.by, stopped.at).says}` : title);
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.target.classList?.contains("grip")) {
      if (state.drag) endDrag(true);
      else if (state.pop) {
        state.pop.tm.remove();
        state.pop = null;
        render();
      } else if (state.sel) {
        state.sel = null;
        render();
      }
      return;
    }
    if (!e.target.classList?.contains("grip")) return;
    const row = gripRow.get(e.target);
    const edge = e.target.dataset.edge;
    const by = { ArrowUp: -STEP, ArrowDown: STEP, PageUp: -60, PageDown: 60 }[e.key];
    if (by) {
      e.preventDefault();
      const stopped = step(row, edge, by);
      // The grid grows to hold an edge the keys take past its top or bottom, as it does under a drag.
      const reached = edge === "start" ? row.from : row.to;
      const band = e.target.closest(".band");
      for (let i = 0; i < 24 && (reached < Number(band.dataset.from) || reached > Number(band.dataset.to)); i++) grow(reached);
      keysOn(row, edge, stopped);
      render();
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      const next = [...e.target.closest(".col").querySelectorAll(".grip")].find((g) => gripRow.get(g) !== row);
      remove(row);
      state.sel = null;
      render();
      say(`${row.name} removed on ${dayName(row.g.day)}. Restore brings it back.`);
      const to = next && [...document.querySelectorAll(".hg.editing .grip")].find((g) => gripRow.get(g) === gripRow.get(next) && g.dataset.edge === next.dataset.edge && g.offsetParent);
      (to || form.querySelector(".tm-day:not([hidden]) .tm-add"))?.focus();
    } else if (e.key === "Escape" && origin?.row.tm === row.tm) {
      e.preventDefault();
      row.set(origin.from, origin.to);
      keysOn(row, edge);
      render();
      say(`${row.name} is back at ${span(row.from, row.to)}.`);
    }
  });

  // ---------- The bar's own controls ----------
  form.addEventListener("input", (e) => {
    const tm = e.target.closest(".tm");
    if (tm) refused.delete(tm);
    state.sel = null;
    if (e.target.name === "day") pick({ day: Number(e.target.value) });
    else render();
  });
  form.addEventListener("change", (e) => {
    if (!e.target.classList.contains("tm-gone")) return;
    const tm = e.target.closest(".tm");
    refused.delete(tm);
    const row = known.get(tm);
    if (row?.isNew && e.target.checked) tm.remove();
    state.sel = null;
    render();
  });
  // ↑ ↓ in a time field step it by 15 minutes.
  form.addEventListener("keydown", (e) => {
    if (!e.target.classList.contains("tm-time") || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    const now = minute(e.target.value);
    if (now === null) return;
    e.preventDefault();
    const to = Math.max(0, Math.min(24 * 60 - 1, (e.key === "ArrowUp" ? Math.floor((now - 1) / STEP) : Math.floor(now / STEP) + 1) * STEP));
    e.target.value = clock(to);
    e.target.dispatchEvent(new Event("input", { bubbles: true }));
  });
  function addHour(g) {
    const taken = liveRows(g).map((r) => [r.from, r.to]).sort((x, y) => x[0] - y[0]);
    const spans = g.kind === "blocked" ? windowsOf(g.day).map((w) => [w.from, w.to]).sort((x, y) => x[0] - y[0]) : [[6 * 60, 22 * 60]];
    const first = g.kind === "activity" ? data.activities[0] : null;
    const length = first ? first.minutes : 60;
    for (const [lo, hi] of spans) {
      let from = lo;
      const need = Math.min(length, hi - lo);
      for (const [a, b] of [...taken, [hi, hi]]) {
        if (g.kind === "activity" || (a - from >= need && from + need <= hi)) {
          const end = g.kind === "activity" ? from + length : Math.min(from + length, hi, a);
          const name = g.kind === "windows" ? guessName(g.day, from, end).name : first?.id;
          return newRow(g, from, Math.min(end, 24 * 60 - 1), name);
        }
        from = Math.max(from, b);
      }
    }
    return null;
  }
  form.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.name === "show_kind" || b.name === "show_place") {
      e.preventDefault();
      pick(b.name === "show_kind" ? { kind: b.value } : { place: b.value });
    } else if (b.name === "add") {
      e.preventDefault();
      const g = group(state.kind, state.day, state.place);
      const row = addHour(g);
      state.sel = null;
      render();
      if (row) {
        (row.named?.type !== "hidden" ? row.named : row.start).focus();
        say(`${row.name} added on ${dayName(g.day)}, ${span(row.from, row.to)}.`);
      } else say("There is no free hour on this day.");
    }
  });
  document.addEventListener("click", (e) => {
    const save = e.target.closest("button[name='save']");
    if (save?.getAttribute("aria-disabled") === "true" && (save.form === form || save.closest("#times-form"))) e.preventDefault();
    const head = e.target.closest(".tg.editing .dh[data-day]");
    if (head) pick({ day: Number(head.dataset.day) });
    const link = e.target.closest("nav.strip a[data-times-day]");
    if (link && !e.metaKey && !e.ctrlKey && !e.shiftKey) {
      e.preventDefault();
      pick({ day: Number(link.dataset.timesDay) });
    }
  });

  // ---------- On a phone, without dragging: a tap on a stretch opens its times with − and + ----------
  function openSheet(row) {
    if (!narrow.matches || !row?.tm.isConnected) return;
    const before = [row.from, row.to];
    const what = WHAT[row.g.kind];
    const layer = h("div", "sheet-layer times-layer phone-only");
    const scrim = h("div", "scrim");
    const sheet = h("div", "sheet times-sheet");
    sheet.setAttribute("role", "dialog");
    sheet.setAttribute("aria-modal", "true");
    sheet.setAttribute("aria-labelledby", "times-sheet-h");
    sheet.tabIndex = -1;
    const title = h("h2", "", row.g.kind === "hours" ? `${row.name} open` : row.name);
    title.id = "times-sheet-h";
    const usual = row.tm.dataset.usual;
    const head = h("div", "sh-head", h("div", "body", title, h("p", "", `${dayName(row.g.day)}, this week only${usual ? ` · Usually ${usual}` : ""}`)));
    const body = h("div", "sh-body");
    const values = {};
    const notes = {};
    const stepper = (edge, words) => {
      const less = h("button", "", icon("minus"));
      const more = h("button", "", icon("plus"));
      less.type = more.type = "button";
      less.setAttribute("aria-label", "15 minutes earlier");
      more.setAttribute("aria-label", "15 minutes later");
      values[edge] = h("span", "value");
      notes[edge] = h("small", "");
      const group = h("span", "stepper", less, values[edge], more);
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", `${row.name} ${words.toLowerCase()}`);
      for (const [b, by] of [[less, -STEP], [more, STEP]]) {
        b.addEventListener("click", () => {
          const stopped = step(row, edge, by);
          held();
          say(stopped ? stopWords(row, edge, stopped.by, stopped.at).says : `${row.name} ${words.toLowerCase()} ${clock(edge === "start" ? row.from : row.to)}`);
          render();
          fill();
        });
      }
      body.append(h("div", "steprow", h("span", "", words, notes[edge]), group));
    };
    stepper("start", "Starts");
    stepper("end", "Ends");
    const fill = () => {
      values.start.textContent = clock(row.from);
      values.end.textContent = clock(row.to);
      notes.start.textContent = "15 minutes a press";
      notes.end.textContent = `${long(row.to - row.from)} long`;
    };
    const close = () => {
      layer.remove();
      state.sheet = null;
      state.sel = null;
      render();
    };
    const gone = h("button", "btn btn-quiet", icon("trash"), row.g.kind === "hours" ? "Remove these hours" : `Remove this ${what}`);
    gone.type = "button";
    gone.style.color = "var(--bad)";
    gone.addEventListener("click", () => {
      remove(row);
      state.sel = null;
      close();
      say(`${row.name} removed on ${dayName(row.g.day)}. Restore brings it back.`);
    });
    body.append(h("div", "btn-row", gone));
    const back = h("button", "btn", row.was ? "Back to usual" : "Back");
    const done = h("button", "btn btn-primary", "Done");
    back.type = done.type = "button";
    back.addEventListener("click", () => {
      const to = usual ? usual.split("–").map(minute) : row.was || before;
      row.set(...to);
      held();
      render();
      fill();
    });
    done.addEventListener("click", close);
    scrim.addEventListener("click", close);
    sheet.addEventListener("keydown", (e) => e.key === "Escape" && close());
    sheet.append(Object.assign(h("span", "grab"), { ariaHidden: "true" }), head, body, h("div", "sh-foot", back, done));
    layer.append(scrim, sheet);
    document.body.append(layer);
    state.sheet = layer;
    const held = () => {
      state.sel = { row, mode: "rest", day: row.g.day, a: row.from, b: row.to, flags: [] };
    };
    held();
    render();
    fill();
    sheet.focus();
  }

  for (const head of document.querySelectorAll(".tg.editing .dh[data-day]")) {
    if (!groups.some((g) => g.day === Number(head.dataset.day))) head.style.cursor = "default";
  }
  render();
})();
