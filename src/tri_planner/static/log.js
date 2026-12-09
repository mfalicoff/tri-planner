// Logging a session by hand: the chosen effort's word under the chips ("6 · Hard"), and the time and effort
// hidden while Skipped is picked. The form works without it.
(() => {
  for (const form of document.querySelectorAll("form.log-form")) {
    const word = form.querySelector(".effort-word");
    const update = () => {
      const effort = form.querySelector("input[name=effort]:checked");
      if (word && effort) {
        word.textContent = `${effort.value} · ${effort.dataset.word}`;
        if (word.nextSibling && word.nextSibling.nodeType === Node.TEXT_NODE) {
          word.nextSibling.textContent = ". How hard the whole session felt, warm-up to cool-down.";
        }
      }
      const skipped = form.querySelector("input[name=how][value=skipped]:checked");
      for (const field of form.querySelectorAll(".log-done")) field.hidden = Boolean(skipped);
    };
    form.addEventListener("change", update);
  }
})();
