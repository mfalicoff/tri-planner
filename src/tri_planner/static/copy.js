// Copy buttons: <button data-copy="element-id"> copies that element's text.
// A newly created token is shown once, on the page the form returns: bring it into view.
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const source = document.getElementById(button.dataset.copy);
  if (!source || !navigator.clipboard) return;
  navigator.clipboard.writeText(source.textContent.trim()).then(() => {
    const label = button.lastChild;
    const before = label.textContent;
    label.textContent = "Copied";
    setTimeout(() => { label.textContent = before; }, 1500);
  });
});

document.addEventListener("DOMContentLoaded", () => {
  const token = document.getElementById("health-token");
  if (token) token.scrollIntoView({ block: "center" });
});
