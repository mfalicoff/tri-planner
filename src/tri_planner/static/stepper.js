// Settings steppers (Strength's sessions a week, the routine's most sessions in a day and commute days): − and +
// within the field's min and max. The field itself stays typeable, so the buttons are skipped by Tab.
(() => {
  for (const stepper of document.querySelectorAll(".stepper")) {
    const input = stepper.querySelector("input");
    if (!input) continue;
    for (const button of stepper.querySelectorAll("button[data-step]")) {
      button.addEventListener("click", () => {
        const value = Number(input.value || 0) + Number(button.dataset.step);
        input.value = String(Math.min(Number(input.max), Math.max(Number(input.min), value)));
      });
    }
  }
})();
