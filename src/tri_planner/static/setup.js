// First-run setup: the hint of the distance picked (step 1), the phases a start date gives (step 2),
// the split weaker sports give and the strength stepper (step 3), the windows of a pattern (step 4). The server works out phases and
// splits (GET /setup/preview), so the rules live in one place. Every step also works without this.
(() => {
  const form = document.querySelector("form.setup");
  if (!form) return;

  // Step 1
  for (const radio of form.querySelectorAll('input[name="race_type"]')) {
    radio.addEventListener("change", () => {
      for (const hint of form.querySelectorAll(".race-hint")) hint.classList.toggle("shown", hint.dataset.race === radio.value);
    });
  }

  let latest = 0;
  async function preview(query) {
    const mine = ++latest;
    try {
      const response = await fetch(`/setup/preview?${query}`, { headers: { Accept: "application/json" } });
      const body = await response.json();
      return mine === latest ? body : null;
    } catch {
      return null;
    }
  }

  // Step 2
  const start = form.querySelector('input[name="plan_start"]');
  const phases = document.getElementById("phase-preview");
  const startHint = document.getElementById("s-start-hint");
  if (start && phases && startHint) {
    start.addEventListener("change", async () => {
      const body = await preview(new URLSearchParams({ plan_start: start.value }));
      if (!body) return;
      if (body.error) {
        startHint.textContent = body.error;
        phases.replaceChildren();
        return;
      }
      const word = body.start_word ? `${body.start_word}. ` : "";
      startHint.textContent = `${word}${body.weeks} weeks before the race ${startHint.dataset.limits}.`;
      phases.replaceChildren(
        ...body.phases.map((p) => {
          const span = document.createElement("span");
          span.style.flex = String(p.weeks);
          const name = document.createElement("strong");
          name.textContent = p.phase;
          span.append(name, p.weeks >= 3 ? `${p.weeks} wk` : String(p.weeks));
          return span;
        }),
      );
    });
  }

  // Step 3
  const chips = document.getElementById("weaker");
  const bar = document.getElementById("split-bar");
  if (chips) {
    const none = chips.querySelector('input[value="none"]');
    const sports = [...chips.querySelectorAll('input:not([value="none"])')];
    // The split follows the weaker sports and, while running is limited, the longest run (`setup.shown_split`).
    const runFields = ["run_limited", "run_longest", "run_run", "run_walk"];
    async function showSplit() {
      if (!bar) return;
      const query = new URLSearchParams();
      for (const input of chips.querySelectorAll("input:checked")) query.append("weaker", input.value);
      if (!query.has("weaker")) query.append("weaker", "none");
      const data = new FormData(form);
      for (const name of runFields) if (data.has(name)) query.set(name, data.get(name));
      const body = await preview(query);
      if (!body || !body.split) return;
      const names = ["Swim", "Bike", "Run"];
      for (const span of bar.querySelectorAll("span[data-sport]")) {
        const i = Number(span.dataset.sport);
        span.style.flex = String(body.split[i]);
        span.textContent = `${names[i]} ${body.split[i]}%`;
      }
      const text = document.getElementById("split-text");
      if (text) text.textContent = `Swim ${body.split[0]}%, bike ${body.split[1]}%, run ${body.split[2]}%.`;
    }
    chips.addEventListener("change", (event) => {
      if (event.target === none && none.checked) for (const s of sports) s.checked = false;
      else if (event.target !== none) none.checked = !sports.some((s) => s.checked);
      showSplit();
    });
    form.addEventListener("change", (event) => {
      if (runFields.includes(event.target.name)) showSplit();
    });
  }
  // Every step: until a time zone is set, the browser's goes with the step, so "today" is the athlete's from step 1.
  const browserZone = form.querySelector('input[name="browser_timezone"]');
  if (browserZone) {
    try {
      browserZone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch {}
  }

  // Step 7: without a town, the time zone field, first set to the browser's zone. A town sets its own.
  const place = form.querySelector('input[name="place"]');
  const zone = document.getElementById("l-tz");
  const zoneField = document.getElementById("l-tz-field");
  if (place && zone && zoneField) {
    if ("guess" in zone.dataset) {
      let browser = "";
      try {
        browser = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
      } catch {}
      if ([...zone.options].some((o) => o.value === browser)) zone.value = browser;
    }
    const shown = () => (zoneField.hidden = place.value.trim() !== "");
    place.addEventListener("input", shown);
  }

  // Step 4: a pattern fills in its windows. The page now shows that pattern's times, so the server reads the
  // times on screen (typed over or not) instead of starting again from the pattern.
  const patternWas = document.getElementById("rt-pattern-was");
  for (const radio of form.querySelectorAll('input[name="rt_pattern"]')) {
    radio.addEventListener("change", () => {
      if (patternWas) patternWas.value = radio.value;
      for (const group of ["wd", "we"]) {
        const list = document.getElementById(`rt-${group}`);
        const template = document.getElementById(`pattern-${radio.value}-${group}`);
        if (list && template) list.replaceChildren(template.content.cloneNode(true));
      }
    });
  }

  for (const stepper of form.querySelectorAll(".stepper")) {
    const input = stepper.querySelector("input");
    for (const button of stepper.querySelectorAll("button[data-step]")) {
      button.addEventListener("click", () => {
        const next = Number(input.value || 0) + Number(button.dataset.step);
        input.value = String(Math.min(Number(input.max), Math.max(Number(input.min), next)));
      });
    }
  }
})();
