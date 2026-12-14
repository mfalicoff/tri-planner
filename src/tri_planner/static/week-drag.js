// Dragging a session (or an other activity) to a time on the Week grid, with a mouse, a finger or a pen. Each window
// says straight away whether it can go there, from the server's checks (#drag-data); over a window that can take it,
// a guide follows the pointer, snapped to the quarter hour, with the time it would be ("Tue 17:15–18:00") or why not
// then. Dropping on a time that can't work takes the nearest one that can. The move goes into the draft week; Esc
// cancels. A finger starts a drag by holding a card still for a moment, so the page still scrolls under a swipe.
(() => {
  const data = JSON.parse(document.getElementById("drag-data")?.textContent || "null");
  const form = document.getElementById("drop-form");
  const hint = document.querySelector(".drag-hint:not(.away-banner):not(.same-banner)");
  if (!data || !form) return;
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const STEP = 15;
  const HOLD = 300; // ms a finger holds still on a card to pick it up
  let press = null; // the pointer pressed on a card: {card, key, x, y, id, timer}
  let key = null; // what is being dragged
  let ghost = null;
  let aim = null; // the time under the pointer: {td, start, at}
  let swallow = false; // the click that ends a drag doesn't follow the card's link

  const clock = (m) => `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
  const target = (td) => (key ? data[key].targets[td.dataset.drop] : null);
  const cards = (cell) => [...cell.querySelectorAll(":scope > .mini:not(.is-source), :scope > .card-slot:not(:has(.is-source)), :scope > .blocked")];

  // The starts a window offers, each {s, ok, text}, from its runs [first, last, ok, text].
  function starts(t) {
    const out = [];
    for (const [first, last, ok, text] of t.times || []) for (let s = first; s <= last; s += STEP) out.push({ s, ok, text });
    return out;
  }

  function clearZone() {
    document.querySelectorAll(".drop-zone").forEach((z) => z.remove());
    document.querySelectorAll(".cell.drop-target").forEach((c) => c.classList.remove("drop-target"));
    aim = null;
  }

  function clear() {
    clearZone();
    document.querySelectorAll(".cell.drop-ok, .cell.drop-no").forEach((c) => c.classList.remove("drop-ok", "drop-no"));
    document.querySelectorAll(".cell .why, .cell .drop-label").forEach((e) => e.remove());
    document.querySelectorAll(".cell .free[hidden]").forEach((e) => (e.hidden = false));
    document.querySelectorAll(".is-source").forEach((e) => e.classList.remove("is-source"));
    document.body.classList.remove("dragging");
    ghost?.remove();
    ghost = null;
    if (hint) hint.hidden = true;
    if (press?.timer) clearTimeout(press.timer);
    press = null;
    key = null;
  }

  function begin() {
    key = press.key;
    swallow = true;
    press.card.classList.add("is-source");
    document.body.classList.add("dragging");
    ghost = document.createElement("div");
    ghost.className = "drag-ghost";
    ghost.textContent = data[key].name;
    document.body.append(ghost);
    if (hint) {
      hint.querySelector(".drag-name").textContent = data[key].name;
      hint.hidden = false;
    }
    for (const td of document.querySelectorAll("td[data-drop]")) {
      const t = target(td);
      const cell = td.querySelector(".cell");
      if (!t || !cell) continue;
      const open = t.ok && starts(t).some((x) => x.ok);
      if (open) {
        cell.classList.add("drop-ok");
        if (!cell.querySelector(".mini, .blocked")) {
          const label = document.createElement("span");
          label.className = "drop-label";
          label.textContent = "Drop at a time";
          const free = cell.querySelector(".free");
          if (free) free.hidden = true;
          cell.append(label);
        }
      } else {
        cell.classList.add("drop-no");
        const why = document.createElement("span");
        why.className = "why";
        why.innerHTML = '<i class="i i-blocked" aria-hidden="true"></i>';
        why.append(document.createTextNode(t.reason || "No time free"));
        cell.append(why);
      }
    }
  }

  // The guide in the window under the pointer: the quarter hour there (the window's height is its time), and the
  // nearest start that can work when that one can't.
  function guide(x, y) {
    if (ghost) {
      ghost.style.left = `${x}px`;
      ghost.style.top = `${y}px`;
    }
    const td = document.elementFromPoint(x, y)?.closest?.("td[data-drop]");
    const t = td && target(td);
    const all = t && t.ok ? starts(t) : [];
    if (!all.length) return clearZone();
    const cell = td.querySelector(".cell");
    const box = cell.getBoundingClientRect();
    const minutes = data[key].minutes;
    const frac = Math.min(Math.max((y - box.top) / Math.max(box.height, 1), 0), 1);
    const want = t.from + frac * Math.max(t.to - t.from - minutes, 0);
    const here = all.reduce((a, b) => (Math.abs(b.s - want) < Math.abs(a.s - want) ? b : a));
    const near = here.ok ? here : all.filter((c) => c.ok).reduce((a, b) => (Math.abs(b.s - here.s) < Math.abs(a.s - here.s) ? b : a), { s: Infinity });
    const at = near.s === Infinity ? null : near.s;
    if (aim && aim.td === td && aim.start === here.s) return;
    clearZone();
    aim = { td, start: here.s, at };
    cell.classList.add("drop-target");
    const zone = document.createElement("div");
    zone.className = here.ok ? "drop-zone" : "drop-zone no";
    zone.setAttribute("role", "status");
    const day = DAYS[Number(td.dataset.drop.split("|")[0])];
    const main = document.createElement("span");
    const more = document.createElement("span");
    more.className = "then";
    if (here.ok) {
      main.textContent = [`${day} ${clock(here.s)}–${clock(here.s + minutes)}`, here.text, t.swap, t.cost].filter(Boolean).join(" · ");
    } else {
      main.textContent = `Not at ${clock(here.s)}: ${here.text}`;
      if (at !== null) more.textContent = `Drops at ${clock(at)}–${clock(at + minutes)}`;
    }
    zone.append(main);
    if (more.textContent) zone.append(more);
    // Among the window's cards in the order of their times.
    const items = cards(cell);
    const after = items.find((c) => Number((c.matches("[data-at]") ? c : c.querySelector("[data-at]"))?.dataset.at ?? -1) > here.s);
    if (after) after.before(zone);
    else cell.append(zone);
  }

  function drop() {
    if (!aim || aim.at === null) return clear();
    const [day, window] = aim.td.dataset.drop.split(/\|(.*)/s);
    form.key.value = key;
    form.day.value = day;
    form.window.value = window;
    form.position.value = 0;
    form.start.value = clock(aim.at);
    form.submit();
    clear();
  }

  document.addEventListener("dragstart", (e) => {
    // The cards' own links and text never start the browser's drag: the pointer drag below does it.
    if (e.target.closest?.("[data-move]")) e.preventDefault();
  });

  document.addEventListener("pointerdown", (e) => {
    const card = e.target.closest?.("[data-move]");
    swallow = false;
    if (!card || !data[card.dataset.move] || e.button > 0 || key) return;
    if (e.target.closest("a.card-more, summary, button")) return;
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
  });

  // A finger that picked a card up moves it instead of scrolling the page.
  document.addEventListener("touchmove", (e) => key && e.preventDefault(), { passive: false });

  document.addEventListener("pointerup", (e) => {
    if (!press || e.pointerId !== press.id) return;
    if (key) {
      guide(e.clientX, e.clientY);
      drop();
    } else clear();
  });

  document.addEventListener("pointercancel", () => key && clear());
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && key) {
      e.preventDefault();
      clear();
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
  // A card a finger holds still on opens no menu: the hold picks it up.
  document.addEventListener("contextmenu", (e) => press?.touch && e.target.closest?.("[data-move]") && e.preventDefault());
})();
