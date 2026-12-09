// Settings: a save can take a few seconds (it re-plans the weeks). The button that was pressed says so, and every
// save button of the form is disabled until the page comes back, so a second click can't send it twice.
(function () {
  const form = document.getElementById("settings-form");
  if (!form) return;
  let sending = false;
  const buttons = () => document.querySelectorAll("#settings-form button:not([type=button]), button[form=settings-form]");
  form.addEventListener("submit", (e) => {
    if (sending) {
      e.preventDefault();
      return;
    }
    sending = true;
    const pressed = e.submitter;
    // A disabled button isn't sent: keep what it says (Reset to defaults) in a hidden field.
    if (pressed && pressed.name) {
      const kept = document.createElement("input");
      kept.type = "hidden";
      kept.name = pressed.name;
      kept.value = pressed.value;
      form.appendChild(kept);
    }
    form.setAttribute("aria-busy", "true");
    setTimeout(() => {
      for (const button of buttons()) button.disabled = true;
      if (pressed && pressed.classList.contains("btn-primary")) {
        pressed.dataset.label = pressed.textContent;
        pressed.textContent = "Saving and re-planning your weeks…";
      }
    }, 0);
  });
  // Back from the browser's cache: the buttons work again.
  window.addEventListener("pageshow", (e) => {
    if (!e.persisted) return;
    sending = false;
    form.removeAttribute("aria-busy");
    for (const button of buttons()) {
      button.disabled = false;
      if (button.dataset.label) button.textContent = button.dataset.label;
    }
  });
})();
