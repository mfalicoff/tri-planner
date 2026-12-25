// Upload buttons: <form data-upload> with a file input sends the file as soon as one is chosen. Sent as a press of a
// button would be (requestSubmit), so an import that re-plans holds the page (replan-busy.js).
document.addEventListener("change", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || input.type !== "file" || !input.files.length) return;
  const form = input.closest("form[data-upload]");
  if (!form) return;
  const label = input.closest("label");
  if (label) label.setAttribute("aria-busy", "true");
  form.requestSubmit();
});
