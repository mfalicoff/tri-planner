// A switch that saves itself: <input data-autosubmit> submits its form when changed (Settings, Calendar).
document.addEventListener("change", (event) => {
  const input = event.target.closest("[data-autosubmit]");
  if (input && input.form) input.form.requestSubmit();
});
