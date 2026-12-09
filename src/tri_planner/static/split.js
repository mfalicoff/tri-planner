// Settings, Hours and sports and Strength: the Weaker sports chips (None or any of the sports),
// the split they suggest before saving, and the strength stepper. The server works out the
// split (GET /api/split), so the rule lives in one place.
(() => {
  const form = document.querySelector("form.settings");
  const chips = document.getElementById("weaker");
  const bar = document.getElementById("split-bar");
  const text = document.getElementById("split-text");
  const advanced = document.getElementById("split-advanced");
  if (!form || !chips || !bar || !advanced) return;
  const sports = ["swim", "bike", "run"];
  const names = ["Swim", "Bike", "Run"];
  const raceFields = ["race_type", "custom_swim_km", "custom_bike_km", "custom_run_km"];
  const own = advanced.dataset.own === "1";
  let latest = 0;

  function showBase(percents) {
    for (const span of bar.querySelectorAll("span[data-sport]")) {
      const i = Number(span.dataset.sport);
      span.style.flex = String(percents[i]);
      span.textContent = `${names[i]} ${percents[i]}%`;
    }
    if (text) text.textContent = `Swim ${percents[0]}%, bike ${percents[1]}%, run ${percents[2]}%.`;
  }

  async function suggest() {
    // The athlete's own split stays as it is; only a suggested one follows the chips.
    if (own) return;
    const data = new FormData(form);
    const query = new URLSearchParams();
    for (const name of raceFields) if (data.has(name)) query.set(name, data.get(name));
    for (const sport of data.getAll("weaker")) query.append("weaker", sport);
    const mine = ++latest;
    let body;
    try {
      const response = await fetch(`/api/split?${query}`, { headers: { Accept: "application/json" } });
      if (!response.ok) return;
      body = await response.json();
    } catch {
      return;
    }
    if (mine !== latest) return;
    for (const [group, percents] of Object.entries(body)) {
      percents.forEach((value, i) => {
        const input = form.elements[`split_${group}_${sports[i]}`];
        if (input) input.value = value;
      });
    }
    // The bar shows the split the plan starts with: Base's, or Build's for a plan too short for a Base.
    const group = bar.dataset.group || "base";
    // While running is limited the bar shows the plan's own result (`setup.shown_split`), not the suggestion.
    if (body[group] && !bar.dataset.fixed) showBase(body[group]);
  }

  chips.addEventListener("change", (event) => {
    const boxes = [...chips.querySelectorAll("input[name=weaker]")];
    const none = boxes.find((b) => b.value === "none");
    if (event.target === none && none.checked) {
      for (const b of boxes) if (b !== none) b.checked = false;
    } else if (event.target !== none) {
      none.checked = !boxes.some((b) => b !== none && b.checked);
    }
    suggest();
  });
  form.addEventListener("change", (event) => {
    if (raceFields.includes(event.target.name)) suggest();
  });

  // The steppers: strength sessions, and the most sessions in a day.
  for (const stepper of document.querySelectorAll(".stepper")) {
    const input = stepper.querySelector("input");
    if (!input) continue;
    for (const button of stepper.querySelectorAll("button[data-step]")) {
      button.addEventListener("click", () => {
        const value = Number(input.value || 0) + Number(button.dataset.step);
        input.value = String(Math.min(Number(input.max), Math.max(Number(input.min), value)));
      });
    }
  }
})();
