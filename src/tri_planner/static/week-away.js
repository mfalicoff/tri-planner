// The day editor (docs/design/screens/week.html: edit-windows, edit-windows-days, away). Its new window's Remove
// closes it. In the Away section, while the days are chosen, the editor's "Windows Wed to Fri", the banner and the grid follow them:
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

// Same windows on: the picked days get the edited day's windows. While they are picked, the hint says what they
// get, Save is named for the days, and the banner and the desktop grid's day heads follow.
for (const form of document.querySelectorAll("form.win-editor")) {
  const box = form.querySelector(".we-days");
  if (!box) continue;
  const day = Number(box.dataset.day);
  const fixed = box.querySelector(".chip[aria-checked=true]");
  const full = (chip) => chip.dataset.full;
  const join = (words) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`);
  const span = (days, name) => {
    const row = days.length > 2 && days.every((d, i) => i === 0 || d === days[i - 1] + 1);
    return row ? `${name(days[0])} to ${name(days.at(-1))}` : join(days.map(name));
  };
  const chipOf = (d) => (d === day ? fixed : box.querySelector(`input[name=same_${d}]`)?.closest(".chip"));
  const clock = (input) => input.value.trim();
  // What the days get: "no morning or evening, After shift 14:45–20:00".
  const describe = () => {
    const gone = [];
    const parts = [];
    for (const row of form.querySelectorAll(".we-win[data-usual], .we-win:has(.we-removed)")) {
      const name = row.querySelector("input[name$=_name]")?.value ?? "";
      const removed = row.querySelector(".we-removed")?.checked;
      const times = `${clock(row.querySelector("input[name$=_start]"))}–${clock(row.querySelector("input[name$=_end]"))}`;
      if (row.dataset.usual === undefined) {
        if (!removed) parts.push(`${name} ${times}`);
      } else if (removed) gone.push(name.toLowerCase());
      else if (times !== row.dataset.usual) parts.push(`${name.toLowerCase()} ${times}`);
    }
    const start = clock(form.querySelector("input[name=new_start]"));
    const end = clock(form.querySelector("input[name=new_end]"));
    if (start || end) parts.push(`${clock(form.querySelector("input[name=new_name]")) || "New window"} ${start}–${end}`);
    if (gone.length) parts.unshift(`no ${gone.length > 1 ? `${gone.slice(0, -1).join(", ")} or ${gone.at(-1)}` : gone[0]}`);
    return parts.join(", ");
  };
  // The windows being saved, as minutes: [name, from, to].
  const minutes = (text) => {
    const [h, m] = text.split(":").map(Number);
    return h * 60 + (m || 0);
  };
  const newWindows = () => {
    const out = [];
    for (const row of form.querySelectorAll(".we-win:has(.we-removed)")) {
      if (row.querySelector(".we-removed").checked) continue;
      const name = row.querySelector("input[name$=_name]").value;
      out.push([name, minutes(clock(row.querySelector("input[name$=_start]"))), minutes(clock(row.querySelector("input[name$=_end]")))]);
    }
    const start = clock(form.querySelector("input[name=new_start]"));
    const end = clock(form.querySelector("input[name=new_end]"));
    if (start && end) out.push([clock(form.querySelector("input[name=new_name]")), minutes(start), minutes(end)]);
    return out;
  };
  const sessions = JSON.parse(box.dataset.sessions || "[]");
  // "Wednesday's strength and sweet-spot intervals, Thursday's threshold swim": what has no place in the new windows.
  const needNewTimes = (days) => {
    const windows = newWindows();
    const byDay = days
      .map((d) => {
        const names = sessions
          .filter((p) => p.day === d && !windows.some(([n, a, b]) => n === p.window && a <= p.from && p.to <= b))
          .map((p) => p.name);
        return names.length ? `${full(chipOf(d))}'s ${join(names)}` : "";
      })
      .filter(Boolean);
    return join(byDay);
  };
  const update = () => {
    const picked = [...box.querySelectorAll("input[name^=same_]:checked")].map((i) => Number(i.value));
    const hint = box.querySelector(".hint");
    const over = box.querySelector(".chip[aria-label$=', over']") ? " Days that are over can't change." : "";
    if (picked.length) {
      const what = describe();
      const verb = picked.length > 1 ? "get" : "gets";
      hint.textContent = `${span(picked, (d) => full(chipOf(d)))} ${verb} these windows too, this week only${what ? `: ${what}` : ""}.${over}`;
    } else hint.textContent = `Pick days to give them these windows too, this week only.${over}`;
    const all = [day, ...picked].sort((a, b) => a - b);
    const save = form.querySelector(".we-save");
    if (save) save.textContent = picked.length ? `Save ${span(all, (d) => chipOf(d).dataset.short)} for this week` : "Save for this week";
    form.querySelector(".we-one-note")?.toggleAttribute("hidden", picked.length > 0);
    const note = form.querySelector(".we-same-note span");
    if (note) {
      const moving = needNewTimes(all);
      const replan = "The week re-plans once when you save: one change, with one Undo.";
      note.textContent = moving ? `${moving} ${moving.includes(" and ") || moving.includes(", ") ? "need" : "needs"} new times. ${replan}` : replan;
    }
    form.querySelector(".we-same-note")?.toggleAttribute("hidden", picked.length === 0);
    const banner = document.querySelector(".same-banner");
    if (banner) {
      const strong = banner.querySelector("strong");
      const also = picked.map((d) => `${full(chipOf(d))}'s`);
      strong.textContent = `Changing ${banner.dataset.name}'s windows for this week${also.length ? `, and ${join(also)}` : ""}`;
      strong.nextElementSibling.textContent = `${picked.length ? "Only these days of this week change." : banner.dataset.one} Your usual weekly routine stays in Settings.`;
    }
    for (const th of document.querySelectorAll(".week-grid thead th[data-day]")) {
      th.classList.toggle("also-day", picked.includes(Number(th.dataset.day)));
    }
  };
  form.addEventListener("change", update);
  form.addEventListener("input", update);
  update();
}
