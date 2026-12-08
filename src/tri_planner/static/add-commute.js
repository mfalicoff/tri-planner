// Settings' Add a commute (docs/design/screens/settings.html, state commute): opens the commute's fields in the
// Weekly routine, like Add a window. Closed, its fields are left out of the form, so Save adds no commute; the
// bin closes it again and empties them.
(() => {
  for (const box of document.querySelectorAll("details.add-commute")) {
    const fields = () => box.querySelectorAll(".commute-box input");
    const sync = () => {
      for (const input of fields()) input.disabled = !box.open;
    };
    box.addEventListener("toggle", () => {
      sync();
      if (box.open) box.querySelector("#cm-route")?.focus();
    });
    box.querySelector("[data-close-commute]")?.addEventListener("click", () => {
      for (const input of fields()) {
        if (input.type === "checkbox" || input.type === "radio") input.checked = input.defaultChecked;
        else input.value = input.defaultValue;
      }
      box.open = false;
      box.querySelector("summary")?.focus();
    });
    sync();
  }
})();
