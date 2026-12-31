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
    if (!el) return null;
    if (el.matches("a[data-go], a[data-close]")) return { link: el.dataset.go ? "a[data-go]" : "a[data-close]" };
    if (el.getAttribute("formmethod") === "post") return { link: "button[formmethod=post]:not(:disabled)" };
    if (!el.name || !el.form) return null;
    // A step's fields go by their row: each row has one of each name.
    const n = [...el.form.elements].filter((x) => x.name === el.name).indexOf(el);
    return { name: el.name, value: el.value, n, go: el.name === "go" };
  }

  function findAgain(form, was) {
    if (!was) return null;
    if (was.link) return layer().querySelector(was.link);
    const items = [...form.elements].filter((x) => x.name === was.name);
    if (was.go) return items.find((x) => x.value === was.value && !x.disabled) || null;
    return items[was.n] || null;
  }

  // Drawing the dialog again takes a moment, and what is pressed meanwhile still counts:
  //
  // - An answer is not drawn in the middle of a press (`pressing`) or under a field being typed in (`typing`): a
  //   button that is gone when it is let go gets no click.
  // - While the answer to a `go` press is under way, the form on the page doesn't have that press in it. The presses
  //   after it wait (`waiting`) and are made in the dialog it brings, and what was picked or typed goes along (`carry`).
  //   Any other request's choices are in the form already: a later press takes its place at once.
  const TAP = 300; // from letting go to the click, at most
  let drawing = 0;
  let asked = null; // the request under way: its press, the form's values as sent, and the dialog it brought
  let waiting = [];
  let mixed = false; // a workout was picked from one sport's list with a press on another waiting: no Add for it
  let pressing = null; // what is held down, or a list of choices being open
  let letGo = 0;
  let typed = null; // the field with something typed that isn't entered yet

  const value = (el) => (el.type === "radio" ? el.checked : el.value);
  const fields = (form) => [...form.elements].filter((x) => x.name && x.type !== "hidden" && x.type !== "submit");

  const typing = () => typed && typed === document.activeElement;
  // Whether the request under way is this dialog's, not one's that was closed.
  const pending = () => asked && asked.old === layer();
  const picked = (form) => form.querySelector("input[name=workout]:checked")?.value;

  // The row a step is in once the asked press has taken one out; -1 for the one taken.
  function row(n) {
    const out = /^rm:(\d+)$/.exec(asked.go);
    if (!out || n < Number(out[1])) return n;
    return n === Number(out[1]) ? -1 : n - 1;
  }

  // What was picked or typed since the request, in the dialog it brought. Whether that changes what it lists.
  function carry(old, form) {
    let lists = false;
    if (asked.other) return lists; // other workouts, other steps
    for (const el of fields(old)) {
      if (asked.sent.get(el) === value(el) || (el.type === "radio" && !el.checked)) continue;
      const same = [...form.elements].filter((x) => x.name === el.name && x.type !== "hidden");
      const was = nameOf(el);
      const to =
        el.type === "radio"
          ? same.find((x) => x.value === el.value)
          : [...form.elements].filter((x) => x.name === el.name)[el.name === "name" ? 0 : row(was.n)];
      if (!to || !same.includes(to)) continue;
      if (el.type === "radio") to.checked = true;
      else to.value = el.value;
      lists = lists || to.matches("[data-redraw]");
    }
    return lists;
  }

  // The waiting presses as they are after the asked one: those on a step follow it, or go with it.
  function follow(presses) {
    return presses.flatMap((go) => {
      const step = /^(n|rm):(\d+)(.*)$/.exec(go);
      if (!step) return [go];
      const n = asked.other ? -1 : row(Number(step[2]));
      return n < 0 ? [] : [`${step[1]}:${n}${step[3]}`];
    });
  }

  // Whether a waiting Add session would add another workout than the one picked when it was pressed: one that isn't
  // offered at the new length, or was picked for the sport before. It isn't made then: the dialog says what there is.
  function another(old, form) {
    if (asked.other) return fields(old).some((el) => el.type === "radio" && asked.sent.get(el) !== el.checked);
    return !!picked(old) && !!picked(form) && picked(old) !== picked(form);
  }

  // The next waiting press that the dialog still offers.
  function pressNext(form, lists) {
    while (waiting.length) {
      const go = waiting.shift();
      if (go === "add") {
        const add = form.querySelector("button[formmethod=post]:not(:disabled)");
        waiting = [];
        if (!add) break;
        form.requestSubmit(add);
        return;
      }
      const by = [...form.querySelectorAll("button[name=go]:not(:disabled)")].find((x) => x.value === go);
      if (by || layer().querySelector(`a[data-go="${go}"]`)) {
        redraw(form, go, by);
        return;
      }
    }
    if (lists) redraw(form, "", document.activeElement);
  }

  function draw() {
    if (!asked || !asked.next || pressing || typing()) return;
    if (!pending()) {
      forget(); // closed meanwhile
      return;
    }
    const { old, next, was, focus } = asked;
    if (old.dataset.fetched) next.dataset.fetched = "1";
    const scroll = old.querySelector(".sh-body") ? old.querySelector(".sh-body").scrollTop : 0;
    const form = next.querySelector("form");
    const before = old.querySelector("form");
    asked.other = before.elements.sport?.value !== form.elements.sport?.value;
    const lists = carry(before, form);
    if (another(before, form)) waiting = waiting.filter((go) => go !== "add");
    // Focus moved on while the answer was under way: it stays where it went.
    const at = document.activeElement;
    const moved = at !== focus && old.contains(at) ? nameOf(at) : null;
    old.replaceWith(next);
    const body = next.querySelector(".sh-body");
    if (body) body.scrollTop = scroll;
    const again = findAgain(form, moved || was) || next.querySelector(".sheet");
    if (again.classList.contains("sheet")) again.setAttribute("tabindex", "-1");
    again.focus({ preventScroll: true });
    mark();
    waiting = follow(waiting);
    asked = null;
    pressNext(form, lists);
    if (!asked) mixed = false;
  }

  async function redraw(form, go, from) {
    const data = new FormData(form);
    data.delete("go");
    if (go) data.set("go", go);
    const url = `${form.action}?${new URLSearchParams(data)}`;
    const mine = ++drawing;
    asked = {
      go,
      old: layer(),
      next: null,
      was: nameOf(from),
      focus: document.activeElement,
      sent: new Map(fields(form).map((el) => [el, value(el)])),
    };
    let next;
    try {
      const response = await fetch(url, { credentials: "same-origin" });
      if (!response.ok) throw new Error(String(response.status));
      next = new DOMParser().parseFromString(await response.text(), "text/html").querySelector("#sheet.add-layer");
    } catch {
      next = null;
    }
    if (mine !== drawing) return; // a later press answered first
    if (!next) {
      if (pending()) location.href = url; // the dialog as a page, as without this script
      forget();
      return;
    }
    asked.next = next;
    draw();
  }

  function forget() {
    drawing += 1;
    asked = null;
    waiting = [];
    mixed = false;
  }

  // A press: at once, or after the one whose answer is under way.
  function press(form, go, from) {
    if (pending() && asked.go) {
      if (go) waiting.push(go);
      setTimeout(draw, 0); // once focus is where the press takes it
      return;
    }
    waiting = [];
    redraw(form, go, from);
  }

  function hold(what) {
    clearTimeout(letGo);
    letGo = 0;
    pressing = what;
    if (what === "list") letGo = setTimeout(() => closed(Date.now() + LIST), TAP);
  }

  // A list of choices closes without a word when nothing is picked: ask, where the browser can say so (`:open`).
  const LIST = 10000; // where it can't, how long a list is taken to be open at most
  const TELLS = CSS.supports("selector(select:open)");
  function closed(until) {
    if (TELLS ? layer()?.querySelector("select:open") : Date.now() < until) letGo = setTimeout(() => closed(until), TAP);
    else release(0);
  }

  // Once the click or the choice that ends the press has been dealt with.
  function release(after) {
    clearTimeout(letGo);
    letGo = setTimeout(() => {
      letGo = 0;
      pressing = null;
      draw();
    }, after);
  }

  const inDialog = (e) => e.target.closest && e.target.closest("#sheet.add-layer");
  document.addEventListener("pointerdown", (e) => {
    if (inDialog(e)) hold(e.target.closest("select") ? "list" : "press");
    else if (pressing) release(0);
  }, true);
  document.addEventListener("pointerup", () => pressing === "press" && release(TAP), true);
  document.addEventListener("click", () => pressing === "press" && release(0), true);
  document.addEventListener("pointercancel", () => pressing && release(0), true);
  // Let go where the page didn't hear it: the pointer moves with nothing held.
  document.addEventListener("pointermove", (e) => {
    if (pressing === "press" && !letGo && e.pointerType === "mouse" && !e.buttons) release(TAP);
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === " " && inDialog(e) && e.target.closest("button")) hold("key");
    else if (inDialog(e) && e.target.closest("select") && !["Tab", "Escape", "Shift"].includes(e.key)) hold("list");
    else if (pressing === "list" && e.key === "Escape") release(0);
  }, true);
  document.addEventListener("keyup", () => pressing === "key" && release(0), true);
  window.addEventListener("blur", () => pressing === "key" && release(0));
  document.addEventListener("focusout", (e) => {
    if (!inDialog(e)) return;
    typed = null;
    if (pressing === "list" && e.target.closest("select")) release(0);
    else setTimeout(draw, 0); // what was typed is done
  });

  document.addEventListener("input", (e) => {
    if (e.target.matches("#add-form input:not([type=radio])")) typed = e.target;
  });

  // Before the page is held for the re-plan (replan-busy.js), which a press that waits doesn't start yet.
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.id !== "add-form" || !layer()) return;
    typed = null; // Enter
    const by = e.submitter;
    if (by && by.getAttribute("formmethod") === "post") {
      if (pending() && asked.go) {
        e.preventDefault();
        if (!mixed) waiting.push("add");
      } else {
        forget(); // Add session: the form posts, with all that was picked
      }
      return;
    }
    e.preventDefault();
    press(form, by && by.name === "go" ? by.value : "", by || document.activeElement);
  }, true);

  // Cancel takes a press that waits along.
  document.addEventListener("click", (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || !inDialog(e)) return;
    if (e.target.closest("a[data-close], a.scrim")) forget();
  });

  // Back to the workouts from the builder: with what was built kept, should the builder open again.
  document.addEventListener("click", (e) => {
    const back = e.target.closest ? e.target.closest("#sheet.add-layer a[data-go]") : null;
    const form = document.getElementById("add-form");
    if (!back || !form || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    typed = null;
    press(form, back.dataset.go, null);
  });

  // A workout picked, a step's length or zone changed: what the dialog says follows.
  document.addEventListener("change", (e) => {
    const el = e.target;
    if (el === typed) typed = null;
    if (el.name === "workout") mixed = waiting.some((go) => go.startsWith("sport:"));
    if (!el.matches || !el.matches("#add-form [data-redraw]")) return;
    if (pressing === "list") release(0);
    press(el.form, "", el);
  });

  // On a desktop the dialog is the page's own: Escape closes it. A phone's sheet is week-phone.js's.
  document.addEventListener("keydown", (e) => {
    const l = layer();
    if (e.key !== "Escape" || !l) return;
    forget(); // as Cancel does
    if (phone.matches) return;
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
