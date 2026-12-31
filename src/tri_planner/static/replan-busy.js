// A re-plan is running (docs/design/screens/replanning.html). Many forms re-plan a week or the weeks ahead before their
// page comes back, and a solve can take seconds. Every form that posts to one of ACTIONS gets the same behaviour:
//
// - straight away the control that was pressed says what is happening and can't be pressed again, and the header, the
//   tabs and the page go inert (the form is sent as it is: nothing is disabled, so the pressed button's value goes);
// - after DELAY, so a fast solve doesn't flash, the page is veiled and a note says in words what is happening
//   (role="status"; the page is aria-busy from the start);
// - after LONG the note says it is taking longer than usual;
// - after LIMIT the page is given back, with a note that says so, a Reload and a Close, where a dragged session's
//   note sits (the bottom of the screen, over no menu or week navigation): the page never stays frozen;
// - when the page comes back from the browser's back/forward cache, all of it is gone.
//
// Why the page is held: the re-plan runs on the server whether or not the page stays, so leaving loses nothing that
// was sent. What leaving risks is the answer (a refusal, or a draft that went stale), a page read while the week is
// half re-planned, and a second action sent from a page that no longer shows what is stored (several forms name a
// row by its place in a list). So the app's own ways out are inert while it runs; the browser's Back, Reload and
// closing the tab are left alone, without the browser's own "Leave site?" prompt.
//
// Without JavaScript the forms post as they always did. A script that sends a re-plan itself (week-drag.js) holds the
// page with `replanBusy.hold(text)` and calls what it returns when the answer is there.
//
// tests/web/test_replan_routes.py reads ACTIONS: every POST route of the app is either matched here or listed there as
// one that doesn't re-plan. A new route that re-plans gets a line here.
(() => {
  const DELAY = 400; // ms before the veil and the note: a fast re-plan shows only the pressed control
  const LONG = 8000; // ms before "taking longer than usual"
  const LIMIT = 60000; // ms before the page is given back

  const WEEK = "Re-planning this week…";
  const WEEKS = "Re-planning your weeks…";
  const SAVE = "Saving and re-planning your weeks…";
  const PLAN = "Saving and updating your plan…";
  // [the form's action, what the pressed control says, what the note says]
  const ACTIONS = [
    [/^\/week\/[^/]+\/.+$/, "Re-planning…", WEEK],
    // A session's id can hold its plan's ("plan-2/run-1"): everything up to the last part.
    [/^\/session\/[^/]+\/.+\/(change|version)$/, "Re-planning…", WEEK],
    [/^\/session\/[^/]+\/.+\/(log|link|unlink)$/, "Saving…", PLAN],
    [/^\/break\/(start|end|undo|skip-activity|hide-event)$/, "Re-planning…", WEEKS],
    [/^\/today\/(pace|step-up|behind)\/[^/]+$/, "Saving…", PLAN],
    [/^\/settings$/, "Saving…", SAVE],
    [/^\/settings\/thresholds\/tests$/, "Saving…", SAVE],
    [/^\/settings\/calendars\/(add|[^/]+|[^/]+\/remove)$/, "Saving…", SAVE],
    [/^\/settings\/macrofactor\/import$/, "Importing…", "Importing and updating your plan…"],
    [/^\/settings\/jobs\/[^/]+\/run$/, "Running…", "Running it now and updating your plan…"],
    [/^\/settings\/data\/delete$/, "Deleting…", "Deleting and re-planning your weeks…"],
    [/^\/setup\/summary$/, "Creating your plan…", "Creating your plan…"],
  ];

  let held = null; // what is running: {timers, inerted, pressed, focus}
  let veil = null;
  let note = null;
  let given = null; // the hold whose "taking too long" is on the page

  function make(tag, cls, ...inside) {
    const e = document.createElement(tag);
    e.className = cls;
    e.append(...inside);
    return e;
  }

  const spinner = () => {
    const s = make("span", "replan-spin");
    s.setAttribute("aria-hidden", "true");
    return s;
  };

  // The note is on the page from the press on, empty: a live region is read when its text changes.
  function region() {
    if (!note || !note.isConnected) {
      note = make("div", "replan-note");
      note.setAttribute("role", "status");
      document.body.append(note);
    }
    return note;
  }

  const scope = () => document.getElementById("main") || document.querySelector("main, form") || document.body;
  // The app's own ways out and everything else that can be pressed: the header, the tabs, Settings and the page (and
  // the link that skips to it).
  const PARTS = ".skip-link, .topbar, nav.tabs, .settings-link, #main, body > form";
  const parts = () => [...document.querySelectorAll(PARTS)];

  function press(control, label) {
    if (!control) return null;
    const name = control.getAttribute("aria-label");
    const was = { control, nodes: [...control.childNodes], width: control.style.minWidth, name };
    // An upload's label says it is busy itself (upload.js): that goes when the page is given back.
    was.busy = control.getAttribute("aria-busy") === "true";
    control.classList.add("is-working");
    control.setAttribute("aria-disabled", "true");
    // A control that is only an icon keeps it, and its name.
    if (control.textContent.trim()) {
      control.style.minWidth = `${control.getBoundingClientRect().width}px`;
      control.replaceChildren(spinner(), label);
      if (was.name !== null) control.setAttribute("aria-label", label);
    }
    return was;
  }

  function release(was) {
    if (!was) return;
    const { control, nodes, width, name } = was;
    control.classList.remove("is-working");
    control.removeAttribute("aria-disabled");
    control.style.minWidth = width;
    if (control.querySelector(":scope > .replan-spin")) control.replaceChildren(...nodes);
    if (name !== null) control.setAttribute("aria-label", name);
    if (was.busy) control.removeAttribute("aria-busy");
  }

  function hold(text, control, label) {
    if (held) return () => {};
    // An earlier hold's "taking too long", still on the page, isn't this one's: it goes.
    done();
    const mine = (held = { timers: [], inerted: [], pressed: null, focus: document.activeElement });
    const later = (ms, f) => mine.timers.push(setTimeout(() => held === mine && f(), ms));
    scope().setAttribute("aria-busy", "true");
    region();
    // After the form is on its way: the pressed control's new words are not what is sent.
    later(0, () => {
      mine.pressed = press(control, label);
      for (const e of parts()) {
        if (e.inert) continue;
        e.inert = true;
        mine.inerted.push(e);
      }
    });
    later(DELAY, () => {
      veil = make("div", "replan-veil");
      document.body.append(veil);
      region().replaceChildren(spinner(), make("span", "replan-says", make("strong", "", text)));
    });
    later(LONG, () => {
      const more = make("span", "replan-more", "This is taking longer than usual. Stay on this page.");
      region().querySelector(".replan-says")?.append(more);
    });
    later(LIMIT, () => {
      free(mine);
      given = mine;
      const reload = make("a", "btn btn-sm", "Reload");
      reload.href = location.href;
      const icon = make("i", "i i-alert");
      icon.setAttribute("aria-hidden", "true");
      const says = make(
        "span",
        "replan-says",
        make("strong", "", "This is taking too long."),
        make("span", "replan-more", "It may still finish. Reload to see where your plan stands."),
      );
      // The note can be put away. With a phone's sheet open, Tab reaches it from the sheet (week-phone.js).
      const close = make("button", "replan-close", make("i", "i i-x"));
      close.type = "button";
      close.setAttribute("aria-label", "Close");
      close.firstChild.setAttribute("aria-hidden", "true");
      close.addEventListener("click", done);
      region().replaceChildren(icon, says, reload, close);
      region().classList.add("is-given-back");
    });
    // Answered after the limit too: its "taking too long" goes, so it isn't over what the caller says next
    // (week-drag.js's own note, a refused move's among them).
    return () => (held === mine || given === mine) && done();
  }

  // The page as it was, the note apart.
  function free(mine) {
    for (const t of mine.timers) clearTimeout(t);
    for (const e of mine.inerted) e.inert = false;
    release(mine.pressed);
    scope().removeAttribute("aria-busy");
    veil?.remove();
    veil = null;
    if (held === mine) held = null;
    if (mine.focus?.isConnected && document.activeElement === document.body) mine.focus.focus({ preventScroll: true });
  }

  // Nothing of it stays on the page: an empty note left behind would go inert with the page under a phone's sheet
  // (week-phone.js), and the next re-plan's words with it.
  function done() {
    if (held) free(held);
    note?.remove();
    note = null;
    given = null;
  }

  function action(form, submitter) {
    const method = (submitter?.getAttribute("formmethod") || form.getAttribute("method") || "get").toLowerCase();
    if (method !== "post") return null;
    const to = new URL(submitter?.getAttribute("formaction") || form.getAttribute("action") || "", location.href);
    if (to.origin !== location.origin) return null;
    // The setup's summary posts Back to the same place: only Create plan plans.
    if (to.pathname === "/setup/summary" && submitter?.value === "back") return null;
    return ACTIONS.find(([path]) => path.test(to.pathname)) || null;
  }

  // A press with Ctrl, Cmd or Shift, or with the middle button, sends the form to another tab or window, and one
  // with Alt saves its answer as a file: this page gets no answer, so it isn't held.
  let elsewhere = -Infinity; // when such a press was made
  const pressed = (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button === 1) elsewhere = performance.now();
  };
  document.addEventListener("click", pressed, true);
  document.addEventListener("auxclick", pressed, true);

  // On the document, after a form's own listeners: one they stopped isn't sent, so nothing is held.
  document.addEventListener("submit", (e) => {
    if (e.defaultPrevented) return;
    const form = e.target;
    if (held) {
      e.preventDefault(); // a second press, or Enter again: one re-plan at a time
      return;
    }
    const target = e.submitter?.getAttribute("formtarget") || form.target;
    if ((target && target !== "_self") || performance.now() - elsewhere < 200) return;
    const found = action(form, e.submitter);
    if (!found) return;
    // A file sent as soon as it is chosen (upload.js) has no button: its label is what was pressed.
    // Enter in a field of the setup presses its hidden first button: the one on the screen says it.
    const shown = e.submitter?.classList.contains("sr-only") ? null : e.submitter;
    const control = shown || form.querySelector("label[aria-busy], .btn-primary:not([type=button])");
    hold(found[2], control, found[1]);
  });

  // Back from the browser's cache: the page works again.
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) done();
  });

  window.replanBusy = { hold };
})();
