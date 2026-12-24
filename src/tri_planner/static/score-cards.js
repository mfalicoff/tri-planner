// What a score means (the Season page's fitness, fatigue and form): each figure is a button whose card opens on hover,
// on keyboard focus and on a tap or click. One is open at a time. Escape, a tap elsewhere or leaving it closes it; the
// pointer can move onto the card, and a click keeps it open until the next one.
(() => {
  const LEAVE_MS = 150;
  let open = null; // { button, card, pinned }
  let leaving = 0;

  function close() {
    clearTimeout(leaving);
    if (!open) return;
    open.card.hidden = true;
    open.button.setAttribute("aria-expanded", "false");
    open = null;
  }

  function show(button, card, pinned) {
    clearTimeout(leaving);
    if (open?.button === button) {
      open.pinned ||= pinned;
      return;
    }
    close();
    card.hidden = false;
    button.setAttribute("aria-expanded", "true");
    open = { button, card, pinned };
  }

  document.querySelectorAll(".explain").forEach((button) => {
    const card = document.getElementById(button.getAttribute("aria-controls"));
    const leave = () => {
      clearTimeout(leaving);
      if (open?.button === button && !open.pinned) leaving = setTimeout(close, LEAVE_MS);
    };
    button.addEventListener("pointerenter", (e) => {
      if (e.pointerType === "mouse" && !open?.pinned) show(button, card, false);
    });
    card.addEventListener("pointerenter", () => clearTimeout(leaving));
    button.addEventListener("pointerleave", leave);
    card.addEventListener("pointerleave", leave);
    button.addEventListener("focus", () => {
      if (button.matches(":focus-visible")) show(button, card, false);
    });
    button.addEventListener("blur", () => {
      if (open?.button === button) close();
    });
    button.addEventListener("click", () => {
      if (open?.button === button && open.pinned) close();
      else show(button, card, true);
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") close();
  });
  document.addEventListener("pointerdown", (e) => {
    if (open && !open.button.contains(e.target) && !open.card.contains(e.target)) close();
  });
})();
