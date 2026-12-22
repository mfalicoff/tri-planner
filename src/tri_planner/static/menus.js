// The Week page's day and session menus (<details> with a role="menu" inside) work as menus from the keyboard:
// ArrowDown or ArrowUp on the button opens the menu on its first or last item, the arrows move between items,
// Home and End go to the ends, and Escape closes it with focus back on its button. Tab still reaches the items.
(() => {
  const items = (menu) => [...menu.querySelectorAll('[role="menuitem"]')];

  function setup(details) {
    const summary = details.querySelector(":scope > summary");
    const menu = details.querySelector(':scope > [role="menu"]');
    if (!summary || !menu || summary.hasAttribute("aria-haspopup")) return; // set up already
    summary.setAttribute("aria-haspopup", "menu");
    const sync = () => summary.setAttribute("aria-expanded", details.open ? "true" : "false");
    sync();
    details.addEventListener("toggle", sync);

    const close = () => {
      details.open = false;
      summary.focus();
    };

    summary.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        details.open = true;
        const list = items(menu);
        list[e.key === "ArrowDown" ? 0 : list.length - 1]?.focus();
      } else if (e.key === "Escape" && details.open) {
        e.preventDefault();
        close();
      }
    });

    menu.addEventListener("keydown", (e) => {
      const list = items(menu);
      const at = list.indexOf(document.activeElement);
      const to = {
        ArrowDown: (at + 1) % list.length,
        ArrowUp: (at - 1 + list.length) % list.length,
        Home: 0,
        End: list.length - 1,
      }[e.key];
      if (to !== undefined) {
        e.preventDefault();
        list[to]?.focus();
      } else if (e.key === "Escape") {
        e.preventDefault();
        close();
      }
    });
  }

  const setupAll = () =>
    document.querySelectorAll("details").forEach((d) => {
      if (d.querySelector(':scope > [role="menu"]')) setup(d);
    });
  setupAll();
  // A drop put a new week on the page (week-drag.js): its menus are new too.
  document.addEventListener("week:shown", setupAll);
})();
