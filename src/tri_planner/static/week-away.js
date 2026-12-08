// The day editor's Away section (docs/design/screens/week.html: away): while the days are chosen, the editor's
// "Windows Wed to Fri", the banner and the grid follow them, the other days away hatched as they will be.
for (const form of document.querySelectorAll("form.win-editor")) {
  const from = form.querySelector("select[name=from]");
  const to = form.querySelector("select[name=to]");
  const on = form.querySelector("input[name=away]");
  if (!from || !to) continue;
  const label = (i, kind) => form.querySelector(`option[value="${i}"]`)?.dataset[kind] ?? "";
  const span = (a, b, kind) => (a === b ? label(a, kind) : `${label(a, kind)} to ${label(b, kind)}`);
  const update = () => {
    let a = Number(from.value);
    let b = Number(to.value);
    if (b < a) [a, b] = [b, a];
    const group = form.querySelector(".we-group");
    if (group) group.textContent = `Windows ${span(a, b, "short")}`;
    const banner = document.querySelector(".away-banner strong");
    if (banner) banner.textContent = `Away from home ${span(a, b, "full")}`;
    const line = document.querySelector(".away-banner strong + span");
    if (line) line.textContent = `Only ${a === b ? "this day of this week changes" : "these days of this week change"}. Your usual weekly routine and facilities stay in Settings.`;
    for (const cell of document.querySelectorAll(".week-grid [data-day]")) {
      const d = Number(cell.dataset.day);
      cell.classList.toggle("away-preview", on.checked && d >= a && d <= b);
    }
  };
  for (const input of [from, to, on]) input.addEventListener("change", update);
  update();
}
