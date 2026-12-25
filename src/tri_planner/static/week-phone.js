// The Week page on a phone (docs/design/screens/week-phone.html). The day strip fills the day in view, and the current
// week opens on today. A session's "…", Move… and the draft's Review open in a sheet over the week: each is a page of
// its own (?act=, ?move=, ?review=1) that works without JavaScript; here the page is fetched and only its sheet is
// shown, so the week stays where it was scrolled. A sheet keeps focus inside it, closes with Escape, Cancel or a tap
// outside it, and gives focus back to the button that opened it.
(() => {
  const phone = window.matchMedia("(max-width: 899px)");
  const header = 56;

  // ---------- The calendar's days ----------
  // Calendar shows one day: the strip (or a drag over the days, week-drag.js) picks which, without loading the page.
  function showDay(day) {
    const days = [...document.querySelectorAll(".hour-day")];
    if (!days.some((d) => Number(d.dataset.day) === day)) return;
    for (const d of days) d.hidden = Number(d.dataset.day) !== day;
    for (const a of document.querySelectorAll("nav.strip [data-show-day]")) {
      if (Number(a.dataset.showDay) === day) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    }
    // The address names the day, so a reload or the way back opens it again.
    const url = new URL(location.href);
    url.searchParams.set("on", day);
    history.replaceState(null, "", url);
  }
  document.addEventListener("week:day", (e) => showDay(e.detail.day));
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-show-day]");
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    showDay(Number(a.dataset.showDay));
  });
  // Hours opened on one day are open on all.
  document.addEventListener(
    "toggle",
    (e) => {
      const from = e.target.matches?.("details.hfold") && e.target.closest(".hour-days");
      if (!from) return;
      const at = [...e.target.closest(".hg").querySelectorAll("details.hfold")].indexOf(e.target);
      for (const g of from.querySelectorAll(".hg")) g.querySelectorAll("details.hfold")[at].open = e.target.open;
    },
    true,
  );

  // ---------- The list's day strip ----------
  function setStrip() {
    const strip = document.querySelector("nav.strip");
    if (!strip?.querySelector("a[href^='#']")) return;
    const links = [...strip.querySelectorAll("a[href^='#']")];
    const days = links.map((a) => document.getElementById(a.getAttribute("href").slice(1))).filter(Boolean);
    const first = strip.querySelector("[aria-current='true']");
    const mark = (link) => {
      for (const a of strip.querySelectorAll("[aria-current]")) a.removeAttribute("aria-current");
      if (link) link.setAttribute("aria-current", "true");
    };
    let queued = false;
    const inView = () => {
      queued = false;
      const line = header + strip.offsetHeight + 24;
      let current = null;
      for (const d of days) if (d.getBoundingClientRect().top <= line) current = d;
      // At the top of the page, the day the page opened on (today) stays filled.
      mark(current ? links.find((a) => a.getAttribute("href") === `#${current.id}`) : first);
    };
    window.addEventListener("scroll", () => {
      if (!queued && strip.isConnected) {
        queued = true;
        requestAnimationFrame(inView);
      }
    }, { passive: true });
    strip.addEventListener("click", (e) => {
      const a = e.target.closest("a[href^='#']");
      if (a) requestAnimationFrame(() => mark(a));
    });
    // The current week opens on today (not when the address names a place, or a sheet is open).
    const today = strip.querySelector("a.today");
    const target = today && document.getElementById(today.getAttribute("href").slice(1));
    if (phone.matches && target && !location.hash && !document.getElementById("sheet") && days.indexOf(target) > 0) {
      // Once the fonts are in (they change the height of everything above), today's day goes right under the strip.
      // Scrolled to by its own position, the same in every engine.
      const toToday = () => {
        const top = target.getBoundingClientRect().top + window.scrollY - (header + strip.offsetHeight + 6);
        window.scrollTo({ top: Math.max(0, top), behavior: "instant" });
        mark(today);
      };
      (document.fonts ? document.fonts.ready : Promise.resolve()).then(() => requestAnimationFrame(toToday));
    }
  }

  setStrip();

  // ---------- Sheets ----------
  const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select, textarea, [tabindex]:not([tabindex='-1'])";
  let opener = null; // the button that opened the first sheet, for focus when the last one closes
  let inerted = [];

  const shown = (e) => e.getClientRects().length > 0;
  const layer = () => document.getElementById("sheet");

  function lock(on) {
    for (const e of inerted) e.inert = false;
    inerted = [];
    document.documentElement.classList.toggle("sheet-on", on);
    if (!on) return;
    // Everything but the sheet: the header, the tabs and the page under it.
    for (let at = layer(); at && at !== document.body; at = at.parentElement) {
      for (const e of at.parentElement.children) {
        // Not the note of a re-plan or its veil (replan-busy.js): a re-plan sent from the sheet says so in them.
        if (e !== at && !e.inert && e.tagName !== "SCRIPT" && !e.matches(".replan-note, .replan-veil")) {
          e.inert = true;
          inerted.push(e);
        }
      }
    }
  }

  function focusIn(l) {
    const sheet = l.querySelector(".sheet");
    sheet.setAttribute("tabindex", "-1");
    const first =
      sheet.querySelector("input:checked") ||
      sheet.querySelector(".sh-body " + FOCUSABLE.split(", ").join(", .sh-body ")) ||
      sheet;
    first.focus({ preventScroll: true });
  }

  function close() {
    const l = layer();
    if (!l) return;
    // A sheet the page opened with (no JavaScript did) goes back to the week as a page: there is nothing under it.
    if (!l.dataset.fetched) {
      location.href = l.dataset.close || location.pathname;
      return;
    }
    l.remove();
    lock(false);
    const back = opener && document.contains(opener) ? opener : null;
    opener = null;
    if (back) back.focus();
  }

  async function open(href, from) {
    let page;
    try {
      const response = await fetch(href, { credentials: "same-origin" });
      if (!response.ok) throw new Error(String(response.status));
      page = new DOMParser().parseFromString(await response.text(), "text/html");
    } catch {
      location.href = href; // the sheet as a page, as without JavaScript
      return;
    }
    const next = page.getElementById("sheet");
    if (!next) {
      location.href = href;
      return;
    }
    next.dataset.fetched = "1";
    const old = layer();
    if (!old) opener = from;
    const main = document.getElementById("main") || document.body;
    if (old) old.replaceWith(next);
    else main.append(next);
    lock(true);
    focusIn(next);
  }

  document.addEventListener("click", (e) => {
    if (!phone.matches || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    const link = e.target.closest("a[data-sheet]");
    if (link) {
      e.preventDefault();
      open(link.href, link);
      return;
    }
    if (layer() && (e.target.closest("#sheet [data-close]") || e.target.closest("#sheet .scrim"))) {
      e.preventDefault();
      close();
    }
  });

  document.addEventListener("keydown", (e) => {
    const l = layer();
    if (!l || !phone.matches) return;
    if (e.key === "Escape") {
      e.preventDefault();
      close();
      return;
    }
    if (e.key !== "Tab") return;
    // Focus stays inside the sheet: Tab past its last control goes back to its first, Shift+Tab the other way.
    // The note of a re-plan that took too long (replan-busy.js) is over the sheet: its Reload and Close come after
    // the sheet's controls.
    const noted = document.querySelectorAll(".replan-note a, .replan-note button");
    const items = [...l.querySelectorAll(".sheet " + FOCUSABLE.split(", ").join(", .sheet ")), ...noted].filter(shown);
    if (!items.length) return;
    const at = items.indexOf(document.activeElement);
    if (e.shiftKey && (at <= 0)) {
      e.preventDefault();
      items[items.length - 1].focus();
    } else if (!e.shiftKey && (at === -1 || at === items.length - 1)) {
      e.preventDefault();
      items[0].focus();
    }
  });

  // A sheet the page opened with: focus in it, the page under it out of reach. Only on a phone, by the media query
  // rather than by the sheet's layout: a script can run before the stylesheet hiding the sheet on a desktop applies
  // (WebKit), and the desktop's Move… dialog would go inert with the rest of the page.
  const initial = layer();
  if (initial && phone.matches) {
    lock(true);
    // Focus on the sheet itself: its first control is a Tab away.
    const sheet = initial.querySelector(".sheet");
    sheet.setAttribute("tabindex", "-1");
    sheet.focus({ preventScroll: true });
  }
  // A window widened past a phone's shows the desktop page under a hidden sheet: nothing stays inert. Narrowed again,
  // the sheet takes the page back.
  phone.addEventListener("change", () => {
    if (layer()) lock(phone.matches);
  });
})();
