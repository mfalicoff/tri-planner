// Settings, Hours and sports: show the phases a new start date, race date or distance gives,
// before saving. The server works them out (GET /api/phases), so the rules live in one place.
(() => {
  const form = document.querySelector("form.settings");
  const preview = document.getElementById("phase-preview");
  const hint = document.getElementById("start-hint");
  if (!form || !preview || !hint) return;
  const limits = hint.textContent.split(". ")[0] + ".";
  const fields = ["plan_start", "race_date", "race_type", "custom_swim_km", "custom_bike_km", "custom_run_km"];
  let latest = 0;

  async function update() {
    const data = new FormData(form);
    const query = new URLSearchParams();
    for (const name of fields) if (data.has(name)) query.set(name, data.get(name));
    const mine = ++latest;
    let body;
    try {
      const response = await fetch(`/api/phases?${query}`, { headers: { Accept: "application/json" } });
      body = await response.json();
    } catch {
      return;
    }
    if (mine !== latest) return;
    if (body.error) {
      hint.textContent = body.error;
      hint.classList.add("error");
      return;
    }
    hint.classList.remove("error");
    hint.textContent = `${limits} This plan: ${body.weeks} weeks.`;
    preview.replaceChildren(
      ...body.phases.map((p) => {
        const span = document.createElement("span");
        span.style.flex = String(p.weeks);
        const name = document.createElement("strong");
        name.textContent = p.phase;
        span.append(name, p.weeks >= 3 ? `${p.weeks} wk` : String(p.weeks));
        return span;
      }),
    );
  }

  form.addEventListener("change", (event) => {
    if (fields.includes(event.target.name)) update();
  });
})();
