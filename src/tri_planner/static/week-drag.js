// Dragging a session (or an other activity) into a window on the Week grid. Each window says straight away whether
// it can go there, from the server's checks (#drag-data); dropping places it before or after what is in the window,
// and the move goes into the draft week. Esc cancels (the browser ends the drag).
(() => {
  const data = JSON.parse(document.getElementById("drag-data")?.textContent || "null");
  const form = document.getElementById("drop-form");
  const hint = document.querySelector(".drag-hint");
  if (!data || !form) return;
  let key = null;
  let slot = null;

  const target = (td) => (key ? data[key].targets[td.dataset.drop] : null);
  const cards = (cell) => [...cell.querySelectorAll(":scope > .mini:not(.dropped-here):not(.is-source), :scope > .card-slot:not(:has(.is-source)), :scope > .blocked")];

  function clearZone() {
    document.querySelectorAll(".drop-zone").forEach((z) => z.remove());
    document.querySelectorAll(".cell.drop-target").forEach((c) => c.classList.remove("drop-target"));
    slot = null;
  }

  function clear() {
    clearZone();
    document.querySelectorAll(".cell.drop-ok, .cell.drop-no").forEach((c) => c.classList.remove("drop-ok", "drop-no"));
    document.querySelectorAll(".cell .why, .cell .drop-label").forEach((e) => e.remove());
    // A drag that ends without a drop shows each window's "Free" again.
    document.querySelectorAll(".cell .free[hidden]").forEach((e) => (e.hidden = false));
    document.querySelectorAll(".is-source").forEach((e) => e.classList.remove("is-source"));
    if (hint) hint.hidden = true;
    key = null;
  }

  document.addEventListener("dragstart", (e) => {
    const card = e.target.closest?.("[data-move]");
    if (!card || !data[card.dataset.move]) return;
    key = card.dataset.move;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", key);
    // The page changes on the next frame, not during dragstart: Safari (WebKit) cancels a drag whose page moves under
    // it as it starts (the hint above the grid pushes it down).
    const dragging = key;
    requestAnimationFrame(() => {
      if (key !== dragging) return;
      card.classList.add("is-source");
      if (hint) {
        hint.querySelector(".drag-name").textContent = data[key].name;
        hint.hidden = false;
      }
      for (const td of document.querySelectorAll("td[data-drop]")) {
        const t = target(td);
        const cell = td.querySelector(".cell");
        if (!t || !cell) continue;
        if (t.ok) {
          cell.classList.add("drop-ok");
          if (!cell.querySelector(".mini, .blocked")) {
            const label = document.createElement("span");
            label.className = "drop-label";
            label.textContent = "Drop here";
            const free = cell.querySelector(".free");
            if (free) free.hidden = true;
            cell.append(label);
          }
        } else {
          cell.classList.add("drop-no");
          const why = document.createElement("span");
          why.className = "why";
          why.innerHTML = '<i class="i i-blocked" aria-hidden="true"></i>';
          why.append(document.createTextNode(t.reason));
          cell.append(why);
        }
      }
    });
  });

  document.addEventListener("dragover", (e) => {
    const td = e.target.closest?.("td[data-drop]");
    const t = td && target(td);
    if (!t || !t.ok) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    const cell = td.querySelector(".cell");
    const items = cards(cell);
    // How many of the window's cards are above the pointer: the place it goes.
    const above = items.filter((c) => {
      const r = c.getBoundingClientRect();
      return r.top + r.height / 2 < e.clientY;
    }).length;
    const best = t.slots.reduce((a, b) => (Math.abs(b.p - above) < Math.abs(a.p - above) ? b : a));
    if (slot && slot.td === td && slot.p === best.p) return;
    clearZone();
    slot = { td, p: best.p };
    cell.classList.add("drop-target");
    const zone = document.createElement("div");
    zone.className = "drop-zone";
    zone.textContent = [best.label, best.times, best.light, t.swap, t.cost].filter(Boolean).join(" · ");
    const before = items[best.p];
    if (before) before.before(zone);
    else cell.append(zone);
  });

  document.addEventListener("drop", (e) => {
    const td = e.target.closest?.("td[data-drop]");
    if (!key || !slot || slot.td !== td) return;
    e.preventDefault();
    const [day, window] = td.dataset.drop.split(/\|(.*)/s);
    form.key.value = key;
    form.day.value = day;
    form.window.value = window;
    form.position.value = slot.p;
    form.submit();
  });

  document.addEventListener("dragend", clear);
})();
