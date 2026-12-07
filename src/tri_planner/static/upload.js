// Upload buttons: <form data-upload> with a file input sends the file as soon as one is chosen.
document.addEventListener("change", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || input.type !== "file" || !input.files.length) return;
  const form = input.closest("form[data-upload]");
  if (!form) return;
  const label = input.closest("label");
  if (label) label.setAttribute("aria-busy", "true");
  form.submit();
});
