// The race-day plan (/race): Print, and a tick on the checklist saved as it is made. Without this script the ticks
// have a Save button and the browser's own menu prints.
document.addEventListener("DOMContentLoaded", () => {
  const print = document.querySelector("[data-print]");
  if (print) {
    print.hidden = false;
    print.addEventListener("click", () => window.print());
  }
  const form = document.querySelector("[data-ticks]");
  if (!form) return;
  const save = form.querySelector("[data-save]");
  save.hidden = true;
  // One save after another, so the last tick made is the last one saved.
  let saving = Promise.resolve();
  form.addEventListener("change", () => {
    const body = new FormData(form);
    body.append("quiet", "1");
    saving = saving
      .then(() => fetch(form.action, { method: "POST", body }))
      .then((answer) => { if (!answer.ok || answer.redirected) throw new Error("not saved"); })
      // Not saved (offline, signed out): the button comes back to try again.
      .catch(() => { save.hidden = false; });
  });
});
