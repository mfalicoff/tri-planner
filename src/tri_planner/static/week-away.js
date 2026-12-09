// The day editor (docs/design/screens/week.html: edit-windows, away). Its new window's Remove closes it. In the
// Away section, while the days are chosen, the editor's "Windows Wed to Fri", the banner and the grid follow them:
// the other days away hatched and tagged, each saying whether what's on it can happen there ("Away: no pool").
const NEED_WORDS = {
  pool: "pool",
  gym: "gym",
  treadmill: "treadmill",
  run_outdoors: "running outdoors",
  indoor_bike: "bike",
  bike: "bike",
};

for (const form of document.querySelectorAll("form.win-editor")) {
  const add = form.querySelector(".we-add");
  form.querySelector(".we-new-remove")?.addEventListener("click", () => {
    for (const input of add.querySelectorAll("input")) input.value = "";
    add.open = false;
  });

  const from = form.querySelector("select[name=from]");
  const to = form.querySelector("select[name=to]");
  const on = form.querySelector("input[name=away]");
  if (!from || !to || !on) continue;
  const label = (i, kind) => form.querySelector(`option[value="${i}"]`)?.dataset[kind] ?? "";
  const span = (a, b, kind) => (a === b ? label(a, kind) : `${label(a, kind)} to ${label(b, kind)}`);
  const update = () => {
    let a = Number(from.value);
    let b = Number(to.value);
    if (b < a) [a, b] = [b, a];
    const there = new Set(
      [...form.querySelectorAll("input[name^=there_]:checked")].map((i) => i.name.slice("there_".length)),
    );
    // Other activities: only those on the days away can be kept on the trip.
    const keep = form.querySelector(".we-keep");
    if (keep) {
      let shown = 0;
      for (const chip of keep.querySelectorAll(".chip[data-day]")) {
        const d = Number(chip.dataset.day);
        chip.hidden = !(d >= a && d <= b);
        if (!chip.hidden) shown += 1;
      }
      keep.hidden = !on.checked || shown === 0;
    }
    const group = form.querySelector(".we-group");
    if (group) group.textContent = `Windows ${span(a, b, "short")}`;
    const days = form.querySelector(".we-new-days");
    if (days) days.textContent = `${span(a, b, "short")} only`;
    const banner = document.querySelector(".away-banner strong");
    if (banner) banner.textContent = `Away from home ${span(a, b, "full")}`;
    const line = document.querySelector(".away-banner strong + span");
    if (line) {
      const which = a === b ? "this day of this week changes" : "these days of this week change";
      line.textContent = `Only ${which}. Your usual weekly routine and facilities stay in Settings.`;
    }
    for (const cell of document.querySelectorAll(".week-grid [data-day]")) {
      const d = Number(cell.dataset.day);
      const own = cell.classList.contains("editing-day") || cell.classList.contains("none");
      const away = on.checked && d >= a && d <= b && !own;
      cell.classList.toggle("away-preview", away);
      cell.querySelector(".away-label")?.remove();
      const needs = [...cell.querySelectorAll(".mini[data-needs]")].map((m) => m.dataset.needs).filter(Boolean);
      if (!away || cell.tagName !== "TD" || !needs.length) continue;
      const missing = needs.find((n) => !there.has(n));
      const text = missing ? `Away: no ${NEED_WORDS[missing]}` : `Away: ${NEED_WORDS[needs[0]]} there`;
      cell.querySelector(".cell")?.insertAdjacentHTML(
        "beforeend",
        `<span class="away-label"><i class="i i-away" aria-hidden="true"></i>${text}</span>`,
      );
    }
  };
  for (const input of form.querySelectorAll("select[name=from], select[name=to], input[name=away], input[name^=there_]"))
    input.addEventListener("change", update);
  update();
}
